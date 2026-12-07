#!/usr/bin/env python3
"""Run arm teleop (xr_teleoperate's teleop_hand_and_arm.py, safety patch applied) and Dex1-1 gripper control at the same time.

  <g1tc python> scripts/teleop/g1tc_teleop.py --network-interface <wired iface to the G1> [--hand right] [--dry-gripper]
      [other args are passed through to teleop_hand_and_arm.py (e.g. --record)]

The upstream files are not modified. This script patches two things in the same process, then runs teleop_hand_and_arm.py.
  1. The Quest connection (televuer's TeleVuer) becomes the same one as quest_gripper.py (pass-through, control panel at the
     upper right, HUD).
  2. The Dex1 controller (robot_hand_unitree.Dex1_1_Gripper_Controller) becomes an extended version. Upstream blocks at startup
     until the state of both hands arrives (one hand alone never proceeds) and its trigger mapping does not fit.
     The extended version's mapping and safety are the same as in quest_gripper.py.
Fixed args: --arm G1_29 --ee dex1 --input-mode controller --display-mode pass-through --ipc.

Controls:
  Start arm tracking : "Reserve start" on the Quest panel (checks teleop standby and arm power), then align the controller
                with the arm in pass-through and squeeze the middle finger (grip). Arm power is checked again just before
                starting. The reservation expires in 60 s. teleop_cmd.py start --iface <iface> on the PC also works.
  Arm tracking  : The arm tracks only while its middle finger is squeezed (left = left arm, right = right arm). On release it
                stops in place while teleop keeps running. On re-squeeze, only the hand motion since that moment is added
                (clutch, so the arm does not jump). Quest data stale for 0.3 s is treated like a release.
  End teleop    : Hold left Y for 1 s in pass-through, the "End teleop" panel button, or teleop_cmd.py stop on the PC
                (all return to the initial pose, then stop).
  Gripper       : Quest A toggles SAFE / ARMED. Follows the trigger only while ARMED. The page button does the same.
  Hand selection: "Both / Right / Left / Stop server" on the page. Starts or swaps the hand server (-n equals --network-interface).
  Trigger sense : "Toggle press = close / open" on the page.
Right after startup, the upstream safe-startup slowly moves both arms to the zero pose. Hang the G1, clear the arms' reach, and
keep a safety person within reach of the power switch (README.md, "Patch").
"""
import argparse
import os
import runpy
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import quest_gripper as qg  # noqa: E402

XR_DIR_DEFAULT = os.path.expanduser("~/g1-teleop-console/xr_teleoperate")
IPC_PREFIX = "@" if sys.platform == "linux" else "/tmp/"   # must match the patched teleop/utils/ipc.py
TELEOP_DATA = f"ipc://{IPC_PREFIX}xr_teleoperate_data.ipc"
TELEOP_HB = f"ipc://{IPC_PREFIX}xr_teleoperate_hb.ipc"

GS = {"armed": False, "invert": False, "links": {}, "lock": threading.Lock(), "dry": False, "teleop": {}, "tv": None, "motion": False,
      "paused": False, "resume_until": 0.0, "grip_prev": {"left": False, "right": False},
      "rehoming": False, "rehome_t0": 0.0, "walk": False,
      "lock_sel": {"right": {4, 5, 6}, "left": {4, 5, 6}},   # joints to lock (0 shoulder pitch ... 6 wrist yaw); default is the 3 wrist joints
      "squeeze": {"right": "mid", "left": "mid"}, "speed": {"right": "weak", "left": "weak"}}   # grip force and speed are per hand
# Gripper during teleop (moves like the grasp test): the command advances toward the target at GRIP_SPEED rad/s, but is never
# allowed further than GRIP_SQUEEZE[level] rad from the measured angle. When the gripper stalls on an object, grip force
# saturates at about kp 5 x that amount.
# The speed cannot exceed the hand server limit (kMaxDq). The upstream default is 2 rad/s and can be changed at build time
# (dex1_server/README.md). Levels above the limit are clamped to it.
GRIP_SPEED = {"weak": 1.8, "mid": 3.6, "strong": 5.0}   # target speed per level [rad/s]; actual speed is min(level, hand server limit)
GRIP_SPEED_LABEL = {"weak": "low", "mid": "mid", "strong": "high"}
GRIP_SQUEEZE = {"weak": 0.1, "mid": 0.5, "strong": 1.0}      # estimated grip force about 0.5 / 2.5 / 5 Nm (kp 5)
GRIP_LABEL = {"weak": "low", "mid": "mid", "strong": "high"}
REHOME_SPEED = 1.0        # arm speed limit while returning to the initial pose [rad/s]
REHOME_TOL = 0.05         # done when every joint is closer to 0 than this
REHOME_TIMEOUT_S = 8.0    # if not done by then, finish using the current pose as the reference
RESUME_INJECT_S = 0.7     # to resume from pause: seconds to feed teleop a both-sticks press (teleop's check is 0.5 s)


# ---------------------------------------------------------------- replacement Dex1 controller
class G1tcDex1Controller:
    """Built with the same args as upstream Dex1_1_Gripper_Controller and fills the same outputs (state/action arrays).
    Input (left/right_gripper_value_in) is TeleData's triggerValue (10 = released, 0 = fully pulled)."""

    def __init__(self, left_gripper_value_in, right_gripper_value_in, dual_gripper_data_lock=None, dual_gripper_state_out=None,
                 dual_gripper_action_out=None, filter=True, fps=200.0, Unit_Test=False, simulation_mode=False,
                 xr_motion_data_ready_in=None):
        self.inp = {"left": left_gripper_value_in, "right": right_gripper_value_in}
        self.lock, self.state_out, self.action_out = dual_gripper_data_lock, dual_gripper_state_out, dual_gripper_action_out
        self.ready_in = xr_motion_data_ready_in
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()
        print("[g1tc] Dex1 controller (g1tc) started", flush=True)

    def _xr_fresh(self, now):
        ready = True
        if self.ready_in is not None:
            with self.ready_in.get_lock():
                ready = bool(self.ready_in.value)
        tv = GS["tv"]
        last = getattr(tv, "last_motion_time", None) if tv is not None else None
        return ready and (last is None or now - last <= 0.5)

    def _loop(self):
        period = 1.0 / 50.0
        cmd_prev = {}
        last = time.monotonic()
        while self.running:
            t0 = time.monotonic()
            dt, last = min(t0 - last, 0.05), t0
            with GS["lock"]:
                links, armed, invert = dict(GS["links"]), GS["armed"], GS["invert"]
            fresh = self._xr_fresh(t0)
            q_now, a_now = {"left": 0.0, "right": 0.0}, {"left": 0.0, "right": 0.0}
            for side, link in links.items():
                # Read the trigger straight from the Quest receiver (TeleVuer). The teleop core writes left/right_gripper_value
                # only after arm tracking starts (START), so before that the trigger had no effect and the initial 0.0
                # (= fully pulled) moved the gripper toward closing.
                # TeleVuer's value is 0 = released, 1 = fully pulled (before TeleData's 10 -> 0 conversion)
                tv = GS["tv"]
                if tv is not None:
                    trig = min(1.0, max(0.0, float(getattr(tv, f"{side}_ctrl_triggerValue", 0.0))))
                else:
                    with self.inp[side].get_lock():
                        raw = self.inp[side].value
                    trig = qg.normalize_input(raw, "controller")
                q, q_t = link.state()
                if q is None or t0 - q_t > 0.5:
                    if q is not None:
                        link.send(q, 0.0, 0.0)          # state stopped: BRAKE
                    cmd_prev.pop(side, None)
                    continue
                target = qg.trigger_to_target(1.0 - trig if invert else trig, qg.OPEN_DEFAULT, qg.CLOSED_DEFAULT)
                if armed and fresh:
                    sq = GRIP_SQUEEZE.get(GS["squeeze"].get(side), 0.5)
                    c = qg.step_toward(cmd_prev.get(side, q), target, GRIP_SPEED.get(GS["speed"].get(side), 1.8) * dt)
                    cmd = min(max(c, q - sq), q + sq)       # never further than sq rad from the measured angle (grip force cap)
                else:
                    cmd = q
                cmd_prev[side] = cmd
                link.send(cmd)
                q_now[side], a_now[side] = q, cmd
                GS["teleop"].setdefault("trig", {})[side] = round(trig, 2)
                GS["teleop"].setdefault("q", {})[side] = round(q, 2)
            if self.state_out is not None and self.action_out is not None and self.lock is not None:
                with self.lock:
                    self.state_out[:] = [q_now["left"], q_now["right"]]
                    self.action_out[:] = [a_now["left"], a_now["right"]]
            time.sleep(max(0.0, period - (time.monotonic() - t0)))


# ---------------------------------------------------------------- gentle lowering even on forced exit (inserted before the safety patch)
SOFT_DAMP_S = 1.5         # debug mode: seconds to send damping
SOFT_RELEASE_S = 1.0      # motion mode: seconds to ramp control authority 1 -> 0
# kd for debug-mode damping (kp is 0). Close to the stock motion controller's damping (legs, waist, shoulders 5.0; ankles 0.2,
# elbows 0.2, wrists 0.01): small for ankles and wrists, 5 for the large joints
DAMP_KD_BIG, DAMP_KD_SMALL = 5.0, 0.3
WEIGHT_IDX = 29           # G1_29_JointIndex.kNotUsedJoint0 (rt/arm_sdk control authority)


def soft_release(ctl, age_s):
    """Make the arms and body gentle right before the safety patch (state-watchdog) force-exits. Called from the send-loop thread.
    Debug mode: send kp 0 damping on all joints for SOFT_DAMP_S s (works without state reports; no jump when comms return).
    Motion mode: keep the last arm target and ramp control authority to 0 over SOFT_RELEASE_S s, handing back to the stock motion controller."""
    msg, dt = ctl.msg, float(getattr(ctl, "control_dt", 1.0 / 250.0))
    pub, crc = ctl.lowcmd_publisher, ctl.crc

    def send():
        msg.crc = crc.Crc(msg)
        pub.Write(msg)

    if getattr(ctl, "motion_mode", False):
        w0 = float(msg.motor_cmd[WEIGHT_IDX].q)
        n = max(1, int(SOFT_RELEASE_S / dt))
        print(f"[g1tc] soft-release: handing control back to the stock motion controller over {SOFT_RELEASE_S:.1f} s (gap {age_s:.3f} s)", flush=True)
        for i in range(n):
            msg.motor_cmd[WEIGHT_IDX].q = w0 * (1.0 - (i + 1) / n)
            send()
            time.sleep(dt)
    else:
        small = {4, 5, 10, 11, 19, 20, 21, 26, 27, 28}          # 4 ankle joints, 6 wrist joints
        for i in range(29):
            m = msg.motor_cmd[i]
            m.kp, m.dq, m.tau = 0.0, 0.0, 0.0
            m.kd = DAMP_KD_SMALL if i in small else DAMP_KD_BIG
        n = max(1, int(SOFT_DAMP_S / dt))
        print(f"[g1tc] soft-release: sending damping to all joints for {SOFT_DAMP_S:.1f} s, then exiting (gap {age_s:.3f} s)", flush=True)
        for _ in range(n):
            send()
            time.sleep(dt)


def install_soft_release(RA):
    """Make robot_arm's G1_29_ArmController remember itself in GS, and insert soft_release before the safety patch's forced exit."""
    base = RA.G1_29_ArmController

    class G1tcArmController(base):
        def __init__(self, *a, **kw):
            GS["arm_ctl"] = self          # remember before the send loop starts (a thread starts inside __init__)
            super().__init__(*a, **kw)

        def ctrl_dual_arm(self, q_target, tauff_target):
            """While returning to the initial pose, ignore the teleop (IK) target and aim at all joints = 0."""
            if GS.get("rehoming"):
                import numpy as np
                return super().ctrl_dual_arm(np.zeros(14), np.zeros(14))
            return super().ctrl_dual_arm(q_target, tauff_target)

        def ctrl_dual_arm_go_home(self):
            """Normal exit: return the arms to the initial pose (upstream). In debug mode, then send damping on all joints for SOFT_DAMP_S s
            before finishing (set kp to 0 while the send loop keeps running, so the arms do not go limp all at once). In motion mode upstream hands back control in 2 s."""
            super().ctrl_dual_arm_go_home()
            if not getattr(self, "motion_mode", False):
                small = {4, 5, 10, 11, 19, 20, 21, 26, 27, 28}
                for i in range(29):
                    m = self.msg.motor_cmd[i]
                    m.kp, m.dq, m.tau = 0.0, 0.0, 0.0
                    m.kd = DAMP_KD_SMALL if i in small else DAMP_KD_BIG
                print(f"[g1tc] normal exit: sending damping to all joints for {SOFT_DAMP_S:.1f} s, then exiting", flush=True)
                time.sleep(SOFT_DAMP_S)

    RA.G1_29_ArmController = G1tcArmController

    # Also remember the IK class (used to compute wrist poses and reset the clutch reference after returning home)
    import teleop.robot_control.robot_arm_ik as RIK
    ik_base = RIK.G1_29_ArmIK

    class G1tcArmIK(ik_base):
        """Joint locking: in the IK optimization, restrict the chosen joints' range to "the locked angle only".
        Upstream builds the range from constants, so the problem is rebuilt here with the range as a parameter that can change later (cost and solver settings are the same as upstream).
        The other joints compensate so the hand matches the controller pose as well as possible. Changes are applied together just before solve_ik (never mid-solve)."""

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            import casadi
            import numpy as np
            m = self.reduced_robot.model
            self.lock_lo, self.lock_hi = np.array(m.lowerPositionLimit, dtype=float), np.array(m.upperPositionLimit, dtype=float)
            self.locks = {}                       # joint index (0-13; left 0-6, right 7-13) -> locked angle
            self._lock_pending = None
            self._lock_mu = threading.Lock()
            self.opti = casadi.Opti()
            self.var_q = self.opti.variable(m.nq)
            self.var_q_last = self.opti.parameter(m.nq)
            self.param_tf_l = self.opti.parameter(4, 4)
            self.param_tf_r = self.opti.parameter(4, 4)
            self.param_lb = self.opti.parameter(m.nq)
            self.param_ub = self.opti.parameter(m.nq)
            self.translational_cost = casadi.sumsqr(self.translational_error(self.var_q, self.param_tf_l, self.param_tf_r))
            self.rotation_cost = casadi.sumsqr(self.rotational_error(self.var_q, self.param_tf_l, self.param_tf_r))
            self.regularization_cost = casadi.sumsqr(self.var_q)
            self.smooth_cost = casadi.sumsqr(self.var_q - self.var_q_last)
            self.opti.subject_to(self.opti.bounded(self.param_lb, self.var_q, self.param_ub))
            self.opti.minimize(50 * self.translational_cost + self.rotation_cost + 0.02 * self.regularization_cost + 0.1 * self.smooth_cost)
            self.opti.solver("ipopt", {"expand": True, "detect_simple_bounds": True, "calc_lam_p": False, "print_time": False,
                                       "ipopt.sb": "yes", "ipopt.print_level": 0, "ipopt.max_iter": 30, "ipopt.tol": 1e-4,
                                       "ipopt.acceptable_tol": 5e-4, "ipopt.acceptable_iter": 5, "ipopt.warm_start_init_point": "yes",
                                       "ipopt.derivative_test": "none", "ipopt.jacobian_approximation": "exact"})
            self.opti.set_value(self.param_lb, self.lock_lo)
            self.opti.set_value(self.param_ub, self.lock_hi)
            GS["arm_ik"] = self

        def set_locks(self, locks: dict):
            """locks = {joint index: angle}. Takes effect from the next solve_ik. Angles are clamped to the joint range."""
            with self._lock_mu:
                self._lock_pending = {int(i): float(min(max(v, self.lock_lo[i]), self.lock_hi[i])) for i, v in locks.items()}

        def solve_ik(self, *a, **kw):
            with self._lock_mu:
                pend, self._lock_pending = self._lock_pending, None
            if pend is not None:
                lb, ub = self.lock_lo.copy(), self.lock_hi.copy()
                for i, v in pend.items():
                    lb[i] = ub[i] = v
                self.opti.set_value(self.param_lb, lb)
                self.opti.set_value(self.param_ub, ub)
                self.locks = pend
            return super().solve_ik(*a, **kw)
    RIK.G1_29_ArmIK = G1tcArmIK
    orig = RA._state_watchdog_fail_closed
    fired = {"done": False}

    def fail_closed(age_s):
        try:
            ctl = GS.get("arm_ctl")
            if ctl is not None and not fired["done"]:
                fired["done"] = True
                soft_release(ctl, age_s)
        except BaseException as e:  # noqa: BLE001  even if softening fails, the original forced exit must still run
            print(f"[g1tc] soft-release failed: {e!r}", flush=True)
        orig(age_s)

    RA._state_watchdog_fail_closed = fail_closed


# ---------------------------------------------------------------- arm clutch (track only while the middle finger is squeezed)
XR_FRESH_S = 0.3          # Quest data older than this is treated like a release
CLUTCH = {s_: {"held": None, "engaged": False, "c0": None, "t0": None} for s_ in ("left", "right")}


def clutch_step(side: str, pose, grip: bool):
    """Return the arm's target pose (4x4, passed to teleop's IK).
    While squeezed: relative to the hand (c0) and target (t0) at the moment of squeezing, add only the hand motion delta (position: difference, orientation: rotation of the difference).
    While released: keep returning the last target (held), so the arm stops in place.
    The first call (= the moment teleop starts tracking) uses the current hand pose as the target (align the controller with the arm before starting)."""
    import numpy as np
    c = CLUTCH[side]
    pose = np.asarray(pose, dtype=float)
    if c["held"] is None:
        c["held"] = pose.copy()
    if grip:
        if not c["engaged"]:
            c["engaged"], c["c0"], c["t0"] = True, pose.copy(), c["held"].copy()
        out = np.eye(4)
        out[:3, :3] = pose[:3, :3] @ c["c0"][:3, :3].T @ c["t0"][:3, :3]
        out[:3, 3] = c["t0"][:3, 3] + (pose[:3, 3] - c["c0"][:3, 3])
        c["held"] = out
        return out
    c["engaged"] = False
    return c["held"].copy()


def make_clutch_wrapper(base_cls):
    """Wrap TeleVuerWrapper's get_tele_data and replace the wrist target poses with the clutched ones. The original class is not modified."""

    class ClutchTeleVuerWrapper(base_cls):
        def get_tele_data(self):
            d = super().get_tele_data()
            now = time.monotonic()
            last = getattr(self.tvuer, "last_motion_time", None)
            fresh = bool(d.motion_data_ready) and (last is None or now - last <= XR_FRESH_S)
            grips = {}
            for side in ("left", "right"):
                g = fresh and (bool(getattr(d, f"{side}_ctrl_squeeze", False))
                               or float(getattr(d, f"{side}_ctrl_squeezeValue", 0.0)) > 0.5)
                grips[side] = g
                setattr(d, f"{side}_wrist_pose", clutch_step(side, getattr(d, f"{side}_wrist_pose"), g))
            GS["grips"] = grips
            # Resume from pause (--motion xr-stale-stop / stick-pause) with the middle finger: when Quest data is fresh, from the moment
            # either middle finger is squeezed feed teleop a both-sticks press for RESUME_INJECT_S s (teleop resumes in 0.5 s).
            # After resuming, the target is built as a delta from the pose at the squeeze, so the arm does not jump. For 2 s after resuming, speed is limited to 2 rad/s
            rising = any(grips[k] and not GS["grip_prev"][k] for k in grips)
            GS["grip_prev"] = dict(grips)
            if GS["motion"] and GS["paused"] and fresh and rising:
                GS["resume_until"] = now + RESUME_INJECT_S
                print("\n[g1tc] middle finger while paused -> sending resume", flush=True)
            if GS["motion"] and now < GS["resume_until"]:
                d.left_ctrl_thumbstick = True
                d.right_ctrl_thumbstick = True
            if GS["motion"]:
                # Upstream --motion ends teleop on right A. Right A is used for gripper SAFE/ARMED (read directly from tvuer),
                # so tell teleop it is not pressed
                d.right_ctrl_aButton = False
            return d

    return ClutchTeleVuerWrapper


def install_pause_watch(logger):
    """Catch teleop's "paused" / "resumed" log lines on the side and mirror them into GS["paused"] (teleop's file is not modified)."""
    import logging

    class _PauseWatch(logging.Handler):
        def emit(self, record):
            msg = record.getMessage().lower()
            if "paused" in msg:
                GS["paused"] = True
            elif "resumed" in msg:
                GS["paused"], GS["resume_until"] = False, 0.0
    logger.addHandler(_PauseWatch())


def wrist_poses(ik, q14):
    """With the IK model, compute the left/right wrist (L_ee / R_ee) poses (4x4, same frame as the IK target) from the 14 arm joint angles."""
    import numpy as np
    import pinocchio as pin
    model = ik.reduced_robot.model
    data = model.createData()
    pin.framesForwardKinematics(model, data, np.asarray(q14, dtype=float))
    out = {}
    for side, fid in (("left", ik.L_hand_id), ("right", ik.R_hand_id)):
        out[side] = np.asarray(data.oMf[fid].homogeneous, dtype=float)
    return out


def rehome_start(say):
    """Start returning to the initial pose. Only while teleop is tracking."""
    ctl = GS.get("arm_ctl")
    if ctl is None:
        say("No arm controller yet (teleop has not started)")
        return
    GS["rehoming"], GS["rehome_t0"] = True, time.monotonic()
    try:
        ctl.set_arm_velocity_limit(REHOME_SPEED)
    except Exception:  # noqa: BLE001
        pass
    say(f"Returning arms to the initial pose ({REHOME_SPEED:.1f} rad/s). Squeeze the middle finger again after they arrive to resume tracking")


def rehome_step(say):
    """While returning, check whether it is done (or timed out), reset the clutch reference to the current wrist pose, and finish."""
    if not GS.get("rehoming"):
        return
    ctl, ik = GS.get("arm_ctl"), GS.get("arm_ik")
    import numpy as np
    q = np.asarray(ctl.get_current_dual_arm_q(), dtype=float)
    done = bool(np.all(np.abs(q) < REHOME_TOL))
    late = time.monotonic() - GS["rehome_t0"] > REHOME_TIMEOUT_S
    if not (done or late):
        return
    if ik is not None:
        poses = wrist_poses(ik, q)
        for side in ("left", "right"):
            CLUTCH[side].update(held=poses[side].copy(), engaged=False, c0=None, t0=None)
    GS["rehoming"] = False
    try:
        ctl.set_arm_velocity_limit(30.0)
    except Exception:  # noqa: BLE001
        pass
    say("Back at the initial pose. Squeeze the middle finger again to resume tracking from here" if done else
        f"Did not finish returning within {REHOME_TIMEOUT_S:.0f} s. Using the current pose as the reference. Squeeze the middle finger again to resume tracking")


# ---------------------------------------------------------------- talking to the existing teleop (IPC)
_ZCTX = None


def _zctx():
    """teleop's IPC_Server closes zmq.Context.instance() on exit, so use a dedicated context here."""
    global _ZCTX
    import zmq
    if _ZCTX is None:
        _ZCTX = zmq.Context()
    return _ZCTX


def teleop_heartbeat(timeout_s=0.3):
    import zmq
    ctx = _zctx()
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.LINGER, 0)
    sub.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    sub.setsockopt_string(zmq.SUBSCRIBE, "")
    sub.connect(TELEOP_HB)
    try:
        return sub.recv_json()
    except Exception:  # noqa: BLE001
        return None
    finally:
        sub.close()


def teleop_stop_direct():
    """Send a stop to teleop with a fresh zmq context, from the UI's child process (after fork). The parent's context is unusable after fork."""
    import zmq
    ctx = zmq.Context()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, 2000)
    req.setsockopt(zmq.RCVTIMEO, 2000)
    req.connect(TELEOP_DATA)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": "CMD_STOP"})
        return req.recv_json()
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}"
    finally:
        req.close()
        ctx.term()


def teleop_stop():
    import zmq
    ctx = _zctx()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, 2000)
    req.setsockopt(zmq.RCVTIMEO, 2000)
    req.connect(TELEOP_DATA)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": "CMD_STOP"})
        return req.recv_json()
    except Exception:  # noqa: BLE001
        return None
    finally:
        req.close()


# ---------------------------------------------------------------- arm power (same check as guard_start in teleop_cmd.py)
class ArmPower:
    """Subscribe to rt/lowstate and report whether the main arm motors are powered (mode=1) and the state is fresh. Teleop has already initialized DDS."""

    def __init__(self):
        import g1_lowstate as gl
        from unitree_sdk2py.core.channel import ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_
        self.core, self.enabled = gl.ARM_CORE_MOTORS, gl.MODE_ENABLED
        self.msg, self.t = None, 0.0
        self.sub = ChannelSubscriber(gl.LOWSTATE_TOPIC, LowState_)
        self.sub.Init(self._cb, 10)

    def _cb(self, m):
        self.msg, self.t = m, time.monotonic()

    def check(self):
        if self.msg is None:
            return False, "rt/lowstate not arriving"
        age = time.monotonic() - self.t
        if age > 0.5:
            return False, f"rt/lowstate silent for {age:.1f} s"
        modes = sorted({int(self.msg.motor_state[i].mode) for i in self.core})
        if modes != [self.enabled]:
            return False, f"Arm motors are not powered (mode={modes}). Start over from damping"
        return True, "Arms powered"


def teleop_start():
    import zmq
    ctx = _zctx()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, 2000)
    req.setsockopt(zmq.RCVTIMEO, 2000)
    req.connect(TELEOP_DATA)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": "CMD_START"})
        return req.recv_json()
    except Exception:  # noqa: BLE001
        return None
    finally:
        req.close()


# ---------------------------------------------------------------- control thread (page, Quest buttons, display)
ARM_RESERVE_S = 60.0     # seconds the start reservation stays valid
HOLD_S = 1.0             # hold time for left Y (stop arms) [s]


# Serial-to-hand mapping of the wrist cameras (RealSense D405); verified on the Quest.
# Example: --wrist-cams right=<serial>,left=<serial>. Default is none (not shown). Can also be set via the G1TC_WRIST_CAMS env var
WRIST_CAMS_DEFAULT = os.environ.get("G1TC_WRIST_CAMS", "none")
WRIST_CAM_POS = {"right": (0.58, -0.25, 0.0), "left": (-0.58, -0.25, 0.0)}
LOCK_TAP_S = 0.5          # left X released sooner than this toggles the left arm lock (a 1 s hold returns to the initial pose)
ARM_JOINT_WORD = ("shoulder pitch", "shoulder roll", "shoulder yaw", "elbow", "wrist roll", "wrist pitch", "wrist yaw")   # order of the 7 arm joints (both arms)
WALK_MAX = 0.3            # upstream walking limit (fwd/back and sideways m/s, turn rad/s). Forward can be changed with --loco-fwd-max; left at default here
WALK_GUIDE = ("Left stick: walk forward/back and sideways (max 0.3 m/s)", "Right stick: turn in place")


def walk_now() -> str:
    """Build the walking command teleop is currently sending from the stick values with the same formula, and describe it (loco_cmd_sent in upstream teleop_hand_and_arm.py).
    Stick values: pushing forward gives y < 0, pushing left gives x < 0 (per televuer's TeleData docs). Command: vx = -left y, vy = -left x, turn = -right x (all x 0.3)."""
    if GS["paused"]:
        return "Now: paused, so not walking (squeeze middle finger to resume)"
    tv = GS.get("tv")
    if tv is None:
        return "Now: waiting for Quest data"
    lx, ly = (float(v) for v in getattr(tv, "left_ctrl_thumbstickValue", (0.0, 0.0))[:2])
    rx = float(getattr(tv, "right_ctrl_thumbstickValue", (0.0, 0.0))[0])
    q = lambda v: round(v * WALK_MAX / 0.05) * 0.05          # 0.05 steps (fewer HUD redraws)
    vx, vy, wz = q(-ly), q(-lx), q(-rx)
    parts = []                                                # units are left to the guide lines so it fits the HUD width (600 px)
    if vx:
        parts.append(f"{'fwd' if vx > 0 else 'back'} {abs(vx):.2f}")
    if vy:
        parts.append(f"{'left' if vy > 0 else 'right'} {abs(vy):.2f}")
    if wz:
        parts.append(f"turn {'left' if wz > 0 else 'right'} {abs(wz):.2f}")
    return "Now: " + (", ".join(parts) if parts else "standing still (push a stick to walk)")


def control_loop(server, bridge, hud, iface, dry, initial_hand):
    link_cache = {}
    a_toggle, y_hold, x_hold = qg.Toggle(), qg.Toggle(), qg.Toggle()
    x_fired = False
    x_down = None                                         # time left X started being pressed (short-tap detection)
    grip_toggles = {"left": qg.Toggle(0.0), "right": qg.Toggle(0.0)}
    y_fired = False
    reserve_until = 0.0
    note, note_until = "", 0.0
    power = ArmPower()

    def say(text, secs=8.0):
        nonlocal note, note_until
        note, note_until = text, time.monotonic() + secs
        print(f"\n[g1tc] {text}", flush=True)

    def select_hand(sel):
        with GS["lock"]:
            GS["armed"] = False
            old = dict(GS["links"])
            GS["links"] = {}
        for l in old.values():
            l.brake(0.2)
        ok = server.start(sel)
        print(f"\n[g1tc] hand -> {sel}: {server.status()}", flush=True)
        if not ok:
            say(f"Hand server: {server.error}")
            return
        new = {}
        for s_ in server.detected:
            if s_ not in link_cache:
                link_cache[s_] = qg.GripperLink(s_, dry)
            new[s_] = link_cache[s_]
        t0 = time.monotonic()
        while any(l.state()[0] is None for l in new.values()) and time.monotonic() - t0 < 5:
            time.sleep(0.05)
        with GS["lock"]:
            GS["links"] = new
            # No ARMED action needed: once the hand starts it follows, and the trigger works only while Quest data
            # is arriving (= while in pass-through) (_xr_fresh in G1tcDex1Controller). Otherwise hold the current angle
            GS["armed"] = True

    def arm_lock_toggle(side):
        """Pass-through button (right A = right arm, left X short press = left arm). If any joint of that arm is locked, release them all;
        otherwise lock the joints selected on the control page (GS["lock_sel"]) at their measured angles at the time of the press."""
        ik, ctl = GS.get("arm_ik"), GS.get("arm_ctl")
        word = "right arm" if side == "right" else "left arm"
        if ik is None or ctl is None:
            say("Joint locking is available once teleop's arms are ready")
            return
        base = 7 if side == "right" else 0
        locks = dict(GS.get("locks", {}))
        mine = [i for i in locks if base <= i < base + 7]
        if mine:
            for i in mine:
                locks.pop(i)
            say(f"Released the {word} lock")
        else:
            sel = sorted(GS["lock_sel"][side])
            if not sel:
                say(f"{word}: no joints selected to lock (select them under \"Lock joints\" on the control page)")
                return
            q = ctl.get_current_dual_arm_q()
            for j in sel:
                locks[base + j] = float(q[base + j])
            say(f"Locked {word} {', '.join(ARM_JOINT_WORD[j] for j in sel)} at the current angle (press again to release)")
        ik.set_locks(locks)
        GS["locks"] = locks

    def xr_fresh(now_=None):
        """Quest controller data arrived within 0.5 s (= in pass-through and operable)."""
        tv_ = GS["tv"]
        last = getattr(tv_, "last_motion_time", 0.0) if tv_ is not None else 0.0
        return bool(last) and time.monotonic() - last <= 0.5

    def try_start(hb):
        """If teleop is on standby and the arms are powered, send start (same checks as teleop_cmd.py start).
        No reservation needed: called the moment the middle finger is squeezed in pass-through. Tracking happens only while squeezed and
        moves by a delta from the hand position at the squeeze, so the arm does not jump on start."""
        nonlocal reserve_until
        if hb.get("START"):
            say("Already tracking")
            return
        if not hb.get("READY"):
            say("Teleop is still preparing. Wait a moment")
            return
        ok, why = power.check()
        if not ok:
            say(f"Not starting: {why}")
            return
        rep = teleop_start()
        reserve_until = 0.0
        say("Arm tracking started" if rep and rep.get("status") == "ok" else f"Failed to send start: {rep}")

    if initial_hand != "none":
        select_hand(initial_hand)
    last_draw = last_diag = last_xr = 0.0
    xr_prev = {"sent": 0}
    hb = {}
    while True:
        now = time.monotonic()
        hr = bridge.take(bridge.hand_req)
        if hr:
            select_hand(qg.HAND_REQ_NAME[hr])
        bridge.alive.value = time.time()                  # mark that the control loop is alive (if stopped, the stop button is sent directly by the child)
        mr = bridge.take(bridge.mode_req)
        with GS["lock"]:
            if mr == 1:
                GS["armed"] = True
            elif mr == 2:
                GS["armed"] = False
            elif mr == 4:
                GS["invert"] = not GS["invert"]
            elif mr == 5:
                GS["invert"] = False
            elif mr == 6:
                GS["invert"] = True
        if mr == 3:
            reserve_until = 0.0
            with GS["lock"]:
                GS["armed"] = False               # hold the gripper at the current angle (no BRAKE, do not release force; do not drop the object)
            say("Teleop ending: holding the gripper, returning arms to the initial pose, then exiting")
            teleop_stop()
        elif mr == 7:
            hb = teleop_heartbeat() or {}
            ok, why = power.check()
            if hb.get("START"):
                say("Already tracking")
            elif not hb.get("READY"):
                say("Teleop is still preparing. Wait a moment, then reserve")
            elif not ok:
                say(f"Not reserving: {why}")
            else:
                reserve_until = now + ARM_RESERVE_S
                say("Start reserved. In pass-through, align the controller with the arm and squeeze the middle finger (grip) to start tracking", ARM_RESERVE_S)
        elif mr == 8:
            reserve_until = 0.0
            say("Reservation cancelled")
        elif 40 <= mr <= 54:
            # Joint locking: the control page buttons select which joints to lock. Lock/release is right A (right arm) / left X short press (left arm) in pass-through.
            # 40 + hand (left 0 / right 7) + joint (shoulder pitch, shoulder roll, shoulder yaw, elbow, wrist roll, wrist pitch, wrist yaw). 54 = release all locks
            ik = GS.get("arm_ik")
            if mr == 54:
                if ik is not None:
                    ik.set_locks({})
                GS["locks"] = {}
                say("Released all joint locks")
            else:
                idx = mr - 40
                side, j = ("left", idx) if idx < 7 else ("right", idx - 7)
                sel_ = GS["lock_sel"][side]
                sel_.symmetric_difference_update({j})
                word = "right arm" if side == "right" else "left arm"
                say(f"{word} joints to lock: {', '.join(ARM_JOINT_WORD[k] for k in sorted(sel_)) or 'none'}"
                    f" (in pass-through, {'right A' if side == 'right' else 'left X short press'} toggles lock/release)")
                # If already locked, apply the new selection immediately (released joints are unlocked, added joints are locked at the current angle)
                locks = dict(GS.get("locks", {}))
                if ik is not None and any(idx_ in locks for idx_ in range(7 * (side == "right"), 7 * (side == "right") + 7)):
                    if j not in sel_:
                        locks.pop(idx, None)
                    elif GS.get("arm_ctl") is not None:
                        locks[idx] = float(GS["arm_ctl"].get_current_dual_arm_q()[idx])
                    ik.set_locks(locks)
                    GS["locks"] = locks
        elif 10 <= mr <= 15 or 20 <= mr <= 31:
            # 10-15: both hands together (old form). 20-31: per hand = 20 + hand (right 0 / left 6) + kind (force 0 / speed 3) + level (weak, mid, strong)
            if mr <= 15:
                sides, kind, lv = ("right", "left"), ("squeeze" if mr <= 12 else "speed"), ("weak", "mid", "strong")[(mr - 10) % 3]
            else:
                k = mr - 20
                sides, kind, lv = (("right", "left")[k // 6],), ("squeeze", "speed")[(k % 6) // 3], ("weak", "mid", "strong")[k % 3]
            for sd in sides:
                GS[kind][sd] = lv
            who = "both hands" if len(sides) == 2 else {"right": "right hand", "left": "left hand"}[sides[0]]
            if kind == "speed":
                say(f"Gripper speed ({who}): {GRIP_SPEED_LABEL[lv]} ({GRIP_SPEED[lv]} rad/s)")
            else:
                say(f"Grip force ({who}): {GRIP_LABEL[lv]} (pushes a further {GRIP_SQUEEZE[lv]} rad after contact)")
        elif mr == 9:
            if (teleop_heartbeat() or {}).get("START"):
                rehome_start(say)
            else:
                say("Arm tracking has not started, so no need to return to the initial pose")
        rehome_step(say)
        tv = GS["tv"]
        if tv is not None:
            # The moment the middle finger (grip) is squeezed. In pass-through (Quest data arriving) and not yet started, start arm tracking
            # (no reservation needed; tracking only while squeezed is the clutch's job)
            for side_ in ("left", "right"):
                sq = bool(getattr(tv, f"{side_}_ctrl_squeeze", False)) or float(getattr(tv, f"{side_}_ctrl_squeezeValue", 0.0)) > 0.5
                if grip_toggles[side_].rising(sq, now) and xr_fresh():
                    hb_ = teleop_heartbeat() or {}
                    if not hb_.get("START"):
                        try_start(hb_)
            if a_toggle.rising(bool(getattr(tv, "right_ctrl_aButton", False)), now) and xr_fresh():
                arm_lock_toggle("right")                          # right A: toggle right arm lock/release
            x = bool(getattr(tv, "left_ctrl_aButton", False))      # left X: short press toggles left arm lock/release, 1 s hold returns to the initial pose
            if x and x_down is None:
                x_down = now
            if not x and x_down is not None:
                if now - x_down < LOCK_TAP_S and not x_fired and xr_fresh():
                    arm_lock_toggle("left")
                x_down = None
            x_hold.rising(x, now)
            if not x:
                x_fired = False
            elif not x_fired and x_hold.held_for(now) >= HOLD_S:
                x_fired = True
                if (teleop_heartbeat() or {}).get("START") and not GS.get("rehoming"):
                    rehome_start(say)
            y = bool(getattr(tv, "left_ctrl_bButton", False))      # left Y
            y_hold.rising(y, now)
            if not y:
                y_fired = False
            elif not y_fired and y_hold.held_for(now) >= HOLD_S:
                y_fired = True
                reserve_until = 0.0
                with GS["lock"]:
                    GS["armed"] = False
                say("Left Y: ending teleop (holding the gripper, returning arms to the initial pose, then exiting)")
                teleop_stop()
        if now - last_xr > 1.0:
            # Diagnostics: every 1 s, even before tracking, print Quest data age, triggers, middle fingers, camera visibility and frames sent
            # (to isolate reports that the controller stops working when the camera is shown)
            last_xr = now
            tv = GS.get("tv")
            try:
                age = time.monotonic() - float(getattr(tv, "last_motion_time", 0.0)) if tv is not None else float("nan")
                lt, rt = (float(getattr(tv, f"{k}_ctrl_triggerValue", float("nan"))) for k in ("left", "right")) if tv is not None else (float("nan"),) * 2
                ls, rs = (float(getattr(tv, f"{k}_ctrl_squeezeValue", float("nan"))) for k in ("left", "right")) if tv is not None else (float("nan"),) * 2
                cam_txt = ""
                if GS.get("cam") is not None:
                    c = GS["cam"]
                    cam_txt = f" / camera {'shown' if c.show.value else 'hidden'} sent {c.sent.value - xr_prev['sent']} frames/s"
                    xr_prev["sent"] = c.sent.value
                print(f"\n[g1tc-xr] Quest data {age:.2f} s ago / trigger L{lt:.1f} R{rt:.1f} / grip L{ls:.2f} R{rs:.2f}{cam_txt}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"\n[g1tc-xr] unavailable: {e!r}", flush=True)
        if now - last_diag > 1.0 and hb.get("START"):
            # Diagnostics: while tracking, every 1 s print the left shoulder pitch target and measurement, control authority (--motion), and which hands grip (to find why an arm does not move)
            last_diag = now
            ctl = GS.get("arm_ctl")
            try:
                tgt = float(ctl.q_target[0]) if ctl is not None else float("nan")
                meas = float(ctl.get_current_dual_arm_q()[0]) if ctl is not None else float("nan")
                w = float(ctl.msg.motor_cmd[WEIGHT_IDX].q) if ctl is not None else float("nan")
                g = GS.get("grips", {})
                print(f"\n[g1tc-diag] L shoulder target {tgt:+.3f} measured {meas:+.3f} diff {tgt - meas:+.3f} / authority {w:.2f} / "
                      f"grip L{int(bool(g.get('left')))} R{int(bool(g.get('right')))} / paused {int(GS['paused'])}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"\n[g1tc-diag] unavailable: {e!r}", flush=True)
        if now - last_draw > 0.3:
            last_draw = now
            hb = teleop_heartbeat() or {}
            reserved = now < reserve_until
            if hb.get("START") and GS.get("rehoming"):
                arm = "Returning home"
            elif hb.get("START") and GS["paused"]:
                arm = "Paused (grip to resume)"
            elif hb.get("START"):
                arm = "Tracking"
            elif hb.get("STOP"):
                arm = "Stopping"
            elif hb.get("READY"):
                arm = "Standby (grip in pass-through to start)"
            else:
                arm = "Preparing"
            with GS["lock"]:
                g = "ARMED" if GS["armed"] and xr_fresh() else "SAFE"     # shown as: in pass-through and following
                inv = GS["invert"]
                sides = sorted(GS["links"])
            trig = GS["teleop"].get("trig", {})
            qd = GS["teleop"].get("q", {})
            first = sides[0] if sides else None
            tag = "  [dry-gripper]" if dry else ""
            pw = power.check()[1]
            shown = note if now < note_until else ""
            bridge.set_status(f"{pw}{tag}  \n{server.status()}",
                              {"hand": server.selection, "grip": g, "inv": inv, "arm": arm, "note": shown, "squeeze": dict(GS["squeeze"]), "speed": dict(GS["speed"]),
                               "locks": sorted(GS.get("locks", {})),
                               "lock_sel": {k: sorted(v) for k, v in GS["lock_sel"].items()}})
            if hud:
                tr = trig.get(first, 0.0) if first else 0.0
                qq = qd.get(first, 0.0) if first else 0.0
                grips = GS.get("grips", {})
                gtxt = "Gripping: " + (", ".join(k for k, v in (("L", grips.get("left")), ("R", grips.get("right"))) if v) or "none")
                if not hb.get("START"):
                    guide = ("Squeeze the middle finger to start arm tracking (only while squeezed)", "Trigger: gripper   Left Y 1 s: end teleop")
                elif GS.get("rehoming"):
                    guide = ("Returning to the initial pose. Squeeze again after arrival", "Left Y 1 s: end teleop")
                elif GS["paused"]:
                    guide = ("Paused: squeeze the middle finger to resume (slow for 2 s)", "Left Y 1 s: end teleop")
                else:
                    lk = GS.get("locks", {})
                    lk_txt = "Locked: " + " ".join(f"{w}{sum(1 for i in lk if b <= i < b + 7)}" for w, b in (("R", 7), ("L", 0))
                                                 if any(b <= i < b + 7 for i in lk)) if lk else "No locks"
                    guide = ("Arm tracks only while the middle finger is squeezed (stops on release)",
                             f"{gtxt}  Left X 1 s: home  Left Y 1 s: end",
                             f"Right A: lock/release right arm  Left X tap: lock/release left arm  ({lk_txt})")
                if GS.get("walk"):
                    guide = (*guide, *WALK_GUIDE, walk_now())          # 5 guide lines (the HUD fits up to the 5th)
                hud.update(f"Arm {arm}  Gripper {'open/close' if g == 'ARMED' else 'hold'} (R force {GRIP_LABEL[GS['squeeze']['right']]} speed {GRIP_SPEED_LABEL[GS['speed']['right']]}, L force {GRIP_LABEL[GS['squeeze']['left']]} speed {GRIP_SPEED_LABEL[GS['speed']['left']]})  Trigger {tr:.1f}  Angle {qq:.1f}{tag}", g == "ARMED" or arm == "Tracking", guide)
        time.sleep(0.05)


# ---------------------------------------------------------------- main
def main() -> int:
    if sys.platform != "linux":
        # macOS starts child processes with "spawn", which cannot pickle the locally defined TeleVuer subclass. Linux already uses fork.
        import multiprocessing
        multiprocessing.set_start_method("fork", force=True)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--network-interface", required=True, help="wired iface to the G1 (e.g. eth0); the same value is used for the hand server")
    ap.add_argument("--hand", choices=qg.HAND_CHOICES, default="both",
                    help="hand to use at startup (default: both). The hand selection was removed from the control page, so the default changed from none to both"
                         " (with none the hand server did not start and the trigger had no effect)")
    ap.add_argument("--server-bin", default=qg.SERVER_BIN_DEFAULT)
    ap.add_argument("--xr-dir", default=XR_DIR_DEFAULT, help="xr_teleoperate (copy)")
    ap.add_argument("--dry-gripper", action="store_true", help="do not send gripper commands (arms are still sent)")
    ap.add_argument("--walk", action="store_true",
                    help="use with --motion. Walk with the sticks (left: fwd/back/sideways up to 0.3 m/s, right: turn up to 0.3 rad/s; upstream walking feature). "
                         "Remove the hanging rig and clear the surroundings")
    ap.add_argument("--motion", action="store_true",
                    help="stay standing: leave the legs to the stock motion controller (ai) and send only the arms via rt/arm_sdk (run teleop with --motion --no-loco). "
                         "ai must be running in standing. Check whether arm_sdk works on this robot by testing at low speed while supported by the hanging rig (this repo has no dedicated test)")
    ap.add_argument("--trigger-opens", action="store_true")
    ap.add_argument("--no-hud", action="store_true")
    ap.add_argument("--hud-pos", type=float, nargs=3, default=(0.62, 0.40, 0.0))
    ap.add_argument("--hud-height", type=float, default=0.20)
    ap.add_argument("--hud-dist", type=float, default=1.5)
    ap.add_argument("--no-cam", action="store_true", help="do not show the G1 camera in pass-through")
    ap.add_argument("--cam-pos", type=float, nargs=3, default=(0.0, 0.0, 0.0),
                    help="position of the G1 camera (default: center of the view; does not overlap the HUD at the upper right)")
    ap.add_argument("--cam-height", type=float, default=0.40, help="height of the G1 camera panel (default 0.40)")
    ap.add_argument("--wrist-cams", default=WRIST_CAMS_DEFAULT,
                    help="assignment of wrist RealSense D405 cameras connected directly to the operator PC (right=serial,left=serial). none to hide")
    ap.add_argument("--wrist-cam-height", type=float, default=0.30)
    ap.add_argument("--check-only", action="store_true", help="apply the patches, then exit without starting teleop (check without a robot)")
    args, rest = ap.parse_known_args()
    rest = [x for x in rest if x != "--"]          # separator when launch_on_damping passes "-- args"
    if args.walk and not args.motion:
        sys.exit("--walk must be used with --motion (walking works only while the stock motion controller is standing)")
    GS["dry"], GS["invert"], GS["motion"], GS["walk"] = args.dry_gripper, args.trigger_opens, args.motion, args.walk

    if not args.check_only:
        qg.check_free(8012)
    sys.path.insert(0, args.xr_dir)                          # teleop package (copy)
    teleop_py = os.path.join(args.xr_dir, "teleop", "teleop_hand_and_arm.py")

    # 0. Set up logging first. teleop_hand_and_arm.py calls logging_mp.basicConfig at the top, but if the patches below import
    #    televuer or teleop parts first, getLogger runs first and it dies with RuntimeError (Logging already started).
    #    Do the same setup here and make teleop's second call a no-op
    import logging_mp
    logging_mp.basicConfig(level=logging_mp.INFO)
    logging_mp.basicConfig = lambda *a, **kw: None

    # 0b. Make DDS channel creation one at a time process-wide. cyclonedds dies with "Failed to encode union, TypeObject..." when
    #     type registration (TypeObject creation) runs concurrently from several threads. The teleop core, the control loop and
    #     the G1 camera create channels at the same time, and the control loop died right after startup
    import unitree_sdk2py.core.channel as uch
    _create, _create_lock = uch.ChannelFactory.CreateChannel, threading.Lock()

    def _create_locked(self, name, type):
        with _create_lock:
            return _create(self, name, type)
    uch.ChannelFactory.CreateChannel = _create_locked

    # 1. Replace the Quest connection
    import televuer.tv_wrapper as tw
    hud = None if args.no_hud else qg.Hud()
    cam = None if args.no_cam else qg.CamFeed()           # G1 head camera (videohub). Start grabbing after DDS init. Hidden at first
    GS["cam"] = cam
    # Wrist cameras (RealSense D405 directly on the operator PC's USB). Unconnected ones still get a slot and report an error
    wrist = []
    if args.wrist_cams != "none":
        found = qg.find_realsense_color()
        for item in args.wrist_cams.split(","):
            side, serial = item.split("=")
            dev = found.get(serial, f"/dev/v4l/by-id/usb-Intel_R__RealSense_TM__Depth_Camera_405_Intel_R__RealSense_TM__Depth_Camera_405_{serial}-video-index4")
            word = {"right": "right hand", "left": "left hand"}.get(side, side)
            feed = qg.CamFeed(source=f"v4l:{dev}", label=f"{word} camera", size=(480, 360))
            pos = WRIST_CAM_POS.get(side, (0.0, -0.3, 0.0))
            wrist.append((feed, pos, args.wrist_cam_height,
                          f"{word} camera (lower {'right' if side == 'right' else 'left'} of pass-through. D405 {serial}{'' if serial in found else ', currently not connected'})"))
    GS["wcams"] = [w[0] for w in wrist]
    bridge = qg.PageBridge()
    bridge.set_status("Starting")
    launcher_urls = [f"https://{ip}:8013" for ip in qg.local_ipv4s() if not ip.startswith("192.168.123.")]
    labels = {"title": "G1 teleop (arms + gripper" + ((", standing, walking)" if args.walk else ", standing)") if args.motion else ", hanging)"), "row2": "Gripper:", "mode_arm": "Gripper ARMED",
              "mode_safe": "Gripper SAFE", "mode_stop": "End teleop (hold the gripper, return the arms, exit safely)"}
    if args.walk:
        labels["walk_guide"] = (f"Walking: {WALK_GUIDE[0]}. {WALK_GUIDE[1]} (max 0.3 rad/s). Releasing the stick stops. "
                                "No walking while paused or when Quest data drops for 0.3 s")
    base = qg.make_g1tc_televuer(tw.TeleVuer, hud, bridge, args.hud_height, args.hud_dist, args.hud_pos, launcher_urls, labels,
                                arm_controls=True, cam=cam, cam_pos=args.cam_pos, cam_height=args.cam_height, cam_dist=args.hud_dist,
                                on_stop=teleop_stop_direct,
                                cams=wrist)

    class G1tcTeleVuer(base):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            GS["tv"] = self
    tw.TeleVuer = G1tcTeleVuer

    # 1b. Make the wrist target poses the clutched version (track only while the middle finger is squeezed). teleop imports televuer.TeleVuerWrapper at run time
    import televuer
    televuer.TeleVuerWrapper = make_clutch_wrapper(televuer.TeleVuerWrapper)

    # 1b'. Pick up the paused state from teleop's (__main__) "paused" / "resumed" log lines
    install_pause_watch(logging_mp.getLogger("__main__"))

    # 1c. Gentle lowering right before the safety patch's forced exit (debug: damping, motion: hand back control)
    import teleop.robot_control.robot_arm as RA
    install_soft_release(RA)

    # 2. Replace the Dex1 controller
    import teleop.robot_control.robot_hand_unitree as rhu
    rhu.Dex1_1_Gripper_Controller = G1tcDex1Controller

    server = qg.HandServer(args.server_bin, args.network_interface)
    if args.check_only:
        print("check-only: ArmController ->", RA.G1_29_ArmController.__name__, "/ fail_closed ->", RA._state_watchdog_fail_closed.__name__)
        print("check-only: TeleVuer ->", tw.TeleVuer.__name__, "/ Wrapper ->", televuer.TeleVuerWrapper.__name__,
              "/ Dex1 ->", rhu.Dex1_1_Gripper_Controller.__name__,
              "/ teleop:", teleop_py, os.path.exists(teleop_py))
        return 0

    started = {"done": False}

    def start_control_when_ready():
        while GS["tv"] is None:                              # wait until TeleVuer exists (= after DDS init)
            time.sleep(0.1)
        started["done"] = True
        if cam is not None:
            cam.start()
        for w in GS["wcams"]:
            w.start()
        try:
            control_loop(server, bridge, hud, args.network_interface, args.dry_gripper, args.hand)
        except Exception as e:  # noqa: BLE001
            # If the control loop dies, the page buttons, gripper and arm start silently stop working. Show it loudly on screen and in the terminal
            import traceback
            traceback.print_exc()
            msg = f"Control loop stopped ({type(e).__name__}). Buttons and gripper do not work. End teleop and start again"
            print(f"\n[g1tc] ❌ {msg}", flush=True)
            bridge.set_status(f"❌ {msg}", {"note": msg})
            if hud is not None:
                hud.update("Control loop stopped", True, ("Buttons and gripper do not work", "Left Y 1 s does not work. Stop from the reception page"))

    threading.Thread(target=start_control_when_ready, daemon=True).start()
    sys.argv = [teleop_py, "--arm", "G1_29", "--ee", "dex1", "--input-mode", "controller", "--display-mode", "pass-through",
                "--ipc", "--network-interface", args.network_interface, *((["--motion"] if args.walk else ["--motion", "--no-loco"]) if args.motion else []), *rest]
    print("Open this URL in the Quest browser and press Pass-through:")
    for ip in qg.local_ipv4s():
        print(f"    https://{ip}:8012/?ws=wss://{ip}:8012")
    # teleop reads the URDF (../assets/g1/...) and IK cache (g1_29_model_cache.pkl) through relative paths with the teleop folder as the
    # working directory. Started from elsewhere, the URDF is not found and it dies after Enter_Debug_Mode (release of ai)
    os.chdir(os.path.dirname(teleop_py))
    try:
        runpy.run_path(teleop_py, run_name="__main__")
    finally:
        with GS["lock"]:
            GS["armed"] = False
            links = dict(GS["links"])
        for l in links.values():
            l.brake()
        server.stop()
        print("[g1tc] gripper braked, hand server stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
