#!/usr/bin/env python3
"""Dex1-1 gripper check, open/close test and calibration. Called by the launcher (quest_launcher.py, step 2). Sends nothing to the arms.

  <g1tc python> scripts/teleop/gripper_check.py inspect   --side both|right|left   # detect and show state (no motion)
  <g1tc python> scripts/teleop/gripper_check.py test      --side both|right|left   # close -> open -> close test (ends closed)
  <g1tc python> scripts/teleop/gripper_check.py alt       --side both|right|left   # preflight: detect -> init check -> right full open/close -> left full open/close (alternating)
  <g1tc python> scripts/teleop/gripper_check.py grasp     --side both|right|left   # grasp test (grip an object, hold, release)
  <g1tc python> scripts/teleop/gripper_check.py calibrate --side both|right|left   # write the zero point (close the hand by hand first; with both hands, one at a time)
  test and grasp take --strength weak|mid|strong (0.1 / 0.5 / 1.0 rad, same as the teleop "grip strength")

Every mode starts the modified hand server (dex1_port_mapped) itself and stops it when done (the hand server is restarted).
Only one process can open the serial port, so this refuses to run while the standalone gripper tool, teleop or another hand server is running.

- inspect: for each detected hand, watch q, temperature and MError for 2 s (the server puts MError in reserve[0]; non-zero is abnormal; 0x8 cleared after unplugging and replugging the box AC adapter).
- test: current angle -> fully closed (0.05 rad) -> fully open (5.2 rad) -> fully closed. Ends closed. The command is decoupled from the measured
  angle and advanced toward the target at 1.8 rad/s (hard requirement: one round trip takes about 5 s or more; the server also limits to 2 rad/s).
  A command only +0.04 rad ahead of the measured angle gave a weak pull at kp 5 and only about 0.5 rad/s.
  Each stage moves on when within 0.15 rad of the target or after 8 s. kp 5, kd 0.05 (same as the official test_gripper).
  Afterwards BRAKE (kp 0, kd 0) at the current angle for 0.5 s. Prints the elapsed time and the measured fully-closed / fully-open angles.
- calibrate: run the stock `dex1_1_gripper_server -c` for one hand at a time and send 's' at its prompt. The server writes the current angle
  to the motor as the zero point (README: close the hand firmly by hand first). Writing while not closed shifts the open/close range. Afterwards run inspect and check that q is near 0.
- alt: preflight before teleop. (1) start the hand server and detect the hands (2) init check (state arrives, MError 0, angle within the stroke, temperature)
  (3) one hand at a time, full open -> full close (right, then left; repeated --rounds times; a hand not being moved gets no command). If (1) or (2) fails, nothing moves.
  It does not write the zero point (calibration needs a person closing the hand by hand; use calibrate separately).
- grasp: grasp test. Fully open -> 3 s prep (put an object between the fingers and support it) -> close at 1.8 rad/s -> after contact, command only
  --squeeze rad (default 0.5) beyond the contact angle. While closing, the command is always kept within --squeeze rad of the measured angle (prevents over-squeezing and excess current;
  the peak grasp current of about 3.5 A on the 24 V 2 A supply is unverified) -> hold for --hold s (default 5) -> fully open (ends ready to remove the object).
  Contact detection: while closing, the measured angle stays CONTACT_GAP rad or more short of the command and the angular speed stays below CONTACT_DQ rad/s for 0.2 s.
  With no object it closes fully and reports "no contact". At 70 C or above, or on MError, it opens immediately and aborts.
  Result: contact angle, estimated torque while holding (mean, max), angle while holding, temperature change.
- Log (test and grasp): ~/g1-teleop-console/logs/gripper_<test>_<side>_<time>.csv, written at 100 Hz. Columns: time, phase, side, command (q, kp, kd), and
  the full server state (q, dq, ddq, tau_est, q_raw, dq_raw, ddq_raw, temperature, lost, reserve[0] = MError, reserve[1], mode).
  The modified server (dex1_port_mapped) fills only q, dq, tau_est (output shaft = motor torque x gear ratio), temperature and MError. The rest stay 0.
  The launcher (step 2) shows a download link.
The last line starts with OK: / NG: (the launcher displays it).
"""
import argparse
import csv
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from quest_gripper import (CLOSED_DEFAULT, HAND_PORTS, HAND_SIDES, KD, KP, OPEN_DEFAULT, SERVER_BIN_DEFAULT,  # noqa: E402
                           HandServer, ports_spec, step_toward)

SIDE_LABEL = {"right": "Right (CH1)", "left": "Left (CH2)", "both": "Both hands"}
# Strength: how far ahead of the measured angle the command may go (rad). Once on an object, grip force saturates at kp 5 x this amount. Same values as teleop (GRIP_SQUEEZE in g1tc_teleop.py)
STRENGTH = {"weak": 0.1, "mid": 0.5, "strong": 1.0}
STRENGTH_LABEL = {"weak": "weak", "mid": "mid", "strong": "strong"}
# Speed: how fast the command advances toward the target (rad/s). The hand server limit kMaxDq defaults to 2.0 and can be raised (e.g. 5.5) at build time (dex1_server/README.md).
# Round trip is about 5.7 / 2.9 / 2.1 s with the raised limit. With the official default (2.0 rad/s), faster tiers are clamped to 2.0
SPEED = {"weak": 1.8, "mid": 3.6, "strong": 5.0}
SPEED_LABEL = {"weak": "weak", "mid": "mid", "strong": "strong"}
RATE_HZ = 50
CMD_SPEED = 1.8            # rad/s. Command speed (full stroke 5.15 rad in about 2.9 s, round trip about 6 s; below the server limit of 2 rad/s)
REACH_TOL, PHASE_S = 0.15, 12.0     # Strength "weak" takes about 7.5 s for the full stroke (simulated), so wait up to 12 s
CALIB_TIMEOUT_S = 25.0
LOG_DIR = os.path.expanduser("~/g1-teleop-console/logs")
LOG_HZ = 100
STATE_FIELDS = ["q", "dq", "ddq", "tau_est", "q_raw", "dq_raw", "ddq_raw", "temperature", "lost", "merror", "reserve1", "mode"]
CONTACT_GAP, CONTACT_DQ, CONTACT_HOLD_S = 0.4, 0.3, 0.2
PREP_S = 3.0
TEMP_STOP = 70
INIT_Q_MIN, INIT_Q_MAX = -0.5, 5.6      # alt: angles allowed in the init check (calibrated range is about -0.06 to 5.35 rad)


def other_servers() -> list:
    """PIDs of running hand servers (comm is truncated to 15 characters)."""
    if not os.path.isdir("/proc"):              # macOS: no /proc, ask pgrep (matches the process name)
        out = subprocess.run(["pgrep", "-f", "dex1_1_gripper"], capture_output=True, text=True).stdout.split()
        return [p for p in out if p != str(os.getpid())]
    pids = []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            with open(f"/proc/{p}/comm") as f:
                if f.read().strip().startswith("dex1_1_gripper"):
                    pids.append(p)
        except OSError:
            pass
    return pids


class Watch:
    """Subscribe to rt/dex1/<side>/state and keep q, temperature, MError and estimated torque."""

    def __init__(self, side):
        from unitree_sdk2py.core.channel import ChannelPublisher, ChannelSubscriber
        from unitree_sdk2py.idl.default import unitree_go_msg_dds__MotorCmd_
        from unitree_sdk2py.idl.unitree_go.msg.dds_ import MotorCmds_, MotorStates_
        self.side, self.lock = side, threading.Lock()
        self.q = self.temp = self.merror = self.tau = None
        self.t = 0.0
        self.full = {}
        self.cmd = (None, 0.0, 0.0)
        self.merrors = set()
        self.temp_max = None
        self.msg = MotorCmds_()
        self.msg.cmds = [unitree_go_msg_dds__MotorCmd_()]
        self.pub = ChannelPublisher(f"rt/dex1/{side}/cmd", MotorCmds_)
        self.pub.Init()
        self.sub = ChannelSubscriber(f"rt/dex1/{side}/state", MotorStates_)
        self.sub.Init(self._on, 10)

    def _on(self, m):
        s = m.states[0]
        with self.lock:
            self.q, self.tau, self.temp, self.t = float(s.q), float(s.tau_est), int(s.temperature), time.monotonic()
            self.merror = int(s.reserve[0])
            self.full = {"q": float(s.q), "dq": float(s.dq), "ddq": float(s.ddq), "tau_est": float(s.tau_est),
                         "q_raw": float(s.q_raw), "dq_raw": float(s.dq_raw), "ddq_raw": float(s.ddq_raw),
                         "temperature": int(s.temperature), "lost": int(s.lost), "merror": int(s.reserve[0]),
                         "reserve1": int(s.reserve[1]), "mode": int(s.mode)}
            self.merrors.add(self.merror)
            self.temp_max = self.temp if self.temp_max is None else max(self.temp_max, self.temp)

    def fresh(self, age=0.5) -> bool:
        return self.q is not None and time.monotonic() - self.t < age

    def send(self, q, kp=KP, kd=KD):
        c = self.msg.cmds[0]
        c.mode, c.q, c.dq, c.tau, c.kp, c.kd = 1, float(q), 0.0, 0.0, float(kp), float(kd)
        self.pub.Write(self.msg)
        self.cmd = (float(q), float(kp), float(kd))

    def snapshot(self):
        with self.lock:
            return dict(self.full), self.t

    def line(self) -> str:
        if self.q is None:
            return f"{SIDE_LABEL[self.side]}: no state received"
        me = f"MError {self.merror:#x}" + (" (abnormal)" if self.merror else "")
        return f"{SIDE_LABEL[self.side]}: q {self.q:.3f} rad, temperature {self.temp} C, {me}, estimated torque {self.tau:+.2f}"


class Recorder:
    """Write all hands' state and commands to CSV at LOG_HZ. phase is the stage name (set by the test code)."""

    def __init__(self, op, side, watches):
        os.makedirs(LOG_DIR, exist_ok=True)
        self.path = os.path.join(LOG_DIR, f"gripper_{op}_{side}_{time.strftime('%Y%m%d_%H%M%S')}.csv")
        self.watches, self.phase, self.stop_ = watches, "start", False
        self.f = open(self.path, "w", newline="")
        self.w = csv.writer(self.f)
        self.w.writerow(["t_s", "wall", "phase", "side", "cmd_q", "cmd_kp", "cmd_kd", "state_age_s"] + STATE_FIELDS)
        self.t0 = time.monotonic()
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()

    def _run(self):
        while not self.stop_:
            now = time.monotonic()
            for w in self.watches:
                full, t = w.snapshot()
                if not full:
                    continue
                cq, kp, kd = w.cmd
                self.w.writerow([f"{now - self.t0:.3f}", f"{time.time():.3f}", self.phase, w.side,
                                 "" if cq is None else f"{cq:.4f}", kp, kd, f"{now - t:.3f}"] + [full[k] for k in STATE_FIELDS])
            time.sleep(1.0 / LOG_HZ)

    def close(self):
        self.stop_ = True
        self.th.join(timeout=1.0)
        self.f.close()
        print(f"CSV: {self.path}", flush=True)


def grasp(watches, rec, squeeze, hold_s, speed=None) -> bool:
    """Open -> prepare -> close (squeeze limited on contact) -> hold -> open. Print per-hand results; return True if every hand completed."""
    speed = speed or CMD_SPEED
    rec.phase = "open"
    move_to(watches, OPEN_DEFAULT, "to open", speed=speed)
    rec.phase = "prepare"
    print(f"Prepare {PREP_S:.0f} s: put an object between the fingers and support it (keep your hand out from between the fingers)", flush=True)
    end = time.monotonic() + PREP_S
    while time.monotonic() < end:
        for w in watches:
            w.send(OPEN_DEFAULT)
        time.sleep(1.0 / RATE_HZ)
    rec.phase = "close"
    cmd = {w.side: w.q for w in watches}
    target = {w.side: CLOSED_DEFAULT for w in watches}
    contact = {}
    slow_since = {w.side: None for w in watches}
    prev = {w.side: (w.q, time.monotonic()) for w in watches}
    abort = ""
    t0 = last = time.monotonic()
    settled_since = None
    while time.monotonic() - t0 < 10.0:
        now = time.monotonic()
        dt, last = min(now - last, 0.05), now
        for w in watches:
            if not w.fresh():
                continue
            q0, tp = prev[w.side]
            dq = (w.q - q0) / max(now - tp, 1e-3)
            prev[w.side] = (w.q, now)
            cmd[w.side] = step_toward(cmd[w.side], target[w.side], speed * dt)
            # Never command more than squeeze rad beyond the measured angle (caps grip force at kp x squeeze without waiting for contact detection;
            # detection lags by about 0.9 s, during which the command would run far past the contact angle)
            cmd[w.side] = max(cmd[w.side], w.q - squeeze)
            w.send(cmd[w.side])
            if w.side not in contact and w.q - cmd[w.side] >= CONTACT_GAP and abs(dq) < CONTACT_DQ:
                slow_since[w.side] = slow_since[w.side] or now
                if now - slow_since[w.side] >= CONTACT_HOLD_S:
                    contact[w.side] = (w.q, now - t0)
                    target[w.side] = max(CLOSED_DEFAULT, w.q - squeeze)
                    print(f"  {SIDE_LABEL[w.side]}: contact q {w.q:.3f} rad ({now - t0:.1f} s). Command limited to {target[w.side]:.3f} rad", flush=True)
            elif w.side not in contact:
                slow_since[w.side] = None
            if (w.temp or 0) >= TEMP_STOP or w.merror:
                abort = f"{SIDE_LABEL[w.side]}: temperature {w.temp} C / MError {w.merror:#x}"
        if abort:
            break
        if all(abs(cmd[w.side] - target[w.side]) < 1e-6 for w in watches):
            settled_since = settled_since or now
            if now - settled_since >= 0.5:
                break
        time.sleep(1.0 / RATE_HZ)
    hold = {w.side: [] for w in watches}
    temp0 = {w.side: w.temp for w in watches}
    if not abort:
        rec.phase = "hold"
        print(f"Hold {hold_s:.0f} s", flush=True)
        end = time.monotonic() + hold_s
        while time.monotonic() < end:
            for w in watches:
                w.send(cmd[w.side])
                if w.fresh():
                    hold[w.side].append((w.q, w.tau))
                if (w.temp or 0) >= TEMP_STOP or w.merror:
                    abort = f"{SIDE_LABEL[w.side]}: temperature {w.temp} C / MError {w.merror:#x}"
            if abort:
                break
            time.sleep(1.0 / RATE_HZ)
    if abort:
        print(f"  Aborted: {abort}. Opening", flush=True)
    rec.phase = "release"
    move_to(watches, OPEN_DEFAULT, "to open", speed=speed)
    rec.phase = "end"
    brake(watches)
    for w in watches:
        hs = hold[w.side]
        c = contact.get(w.side)
        ctxt = f"contact q {c[0]:.3f} rad ({c[1]:.1f} s)" if c else "no contact (no object, or too soft)"
        if hs:
            taus = [abs(t) for _, t in hs]
            qs = [q for q, _ in hs]
            htxt = (f"while holding: estimated torque mean {sum(taus) / len(taus):.2f} / max {max(taus):.2f} Nm, "
                    f"angle {min(qs):.3f} to {max(qs):.3f} rad")
        else:
            htxt = "no hold"
        print(f"  {SIDE_LABEL[w.side]}: {ctxt}, {htxt}, temperature {temp0[w.side]}->{w.temp} C (max {w.temp_max}), "
              f"MError {sorted(hex(x) for x in w.merrors)}", flush=True)
    return not abort


def start_server(binary, iface, side) -> HandServer:
    hs = HandServer(binary, iface)
    hs.start(side)
    return hs


def wait_states(watches, timeout=3.0) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if all(w.fresh() for w in watches):
            return True
        time.sleep(0.05)
    return False


def brake(watches, seconds=0.5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for w in watches:
            w.send(w.q if w.q is not None else 0.0, 0.0, 0.0)
        time.sleep(0.005)


def move_to(watches, target, label, lead=None, speed=None) -> dict:
    """Move every hand to target (rad, or {side: rad} per hand). The command is decoupled from the measured angle and advanced toward target at CMD_SPEED (the server also limits to 2 rad/s).
    If lead is given, the command is kept within lead rad of the measured angle (strength; same motion as teleop).
    A hand has reached the target when its measured angle is within REACH_TOL. Returns (elapsed s, final q, reached) per hand."""
    t0 = last = time.monotonic()
    cmd = {w.side: w.q for w in watches}
    done = {}
    while time.monotonic() - t0 < PHASE_S and len(done) < len(watches):
        now = time.monotonic()
        dt, last = min(now - last, 0.05), now
        for w in watches:
            if not w.fresh():
                continue                     # If state has stalled, do not advance the command (the server holds the last command)
            tgt = target[w.side] if isinstance(target, dict) else target
            cmd[w.side] = step_toward(cmd[w.side], tgt, (speed or CMD_SPEED) * dt)
            if lead is not None:
                cmd[w.side] = min(max(cmd[w.side], w.q - lead), w.q + lead)
            w.send(cmd[w.side])
            if w.side not in done and abs(w.q - tgt) <= REACH_TOL:
                done[w.side] = now - t0
        time.sleep(1.0 / RATE_HZ)
    res = {}
    for w in watches:
        res[w.side] = (done.get(w.side, time.monotonic() - t0), w.q, w.side in done)
        r = res[w.side]
        print(f"  {label:<6} {SIDE_LABEL[w.side]}: {'reached' if r[2] else 'not reached'} {r[0]:.1f} s, q {r[1]:.3f} rad", flush=True)
    return res


def init_problems(watches) -> list:
    """Hands failing the init check (MError, angle outside the stroke, temperature). Used by alt."""
    return [w for w in watches if w.merror or not (INIT_Q_MIN <= w.q <= INIT_Q_MAX) or w.temp >= TEMP_STOP]


def run_inspect_or_test(args, move: bool, op: str = "test") -> int:
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    sides = HAND_SIDES[args.side]
    hs = start_server(args.server_bin, args.iface, args.side)
    print("Hand server: " + " / ".join(hs.lines[-6:]).replace("\n", " ")[-400:], flush=True)
    if not hs.detected:
        hs.stop()
        print(f"NG: no gripper detected ({hs.error or 'unknown'}). Check 24 V, USB (/dev/rcom_ch1, ch2) and the CH mapping")
        return 1
    found = [s for s in sides if s in hs.detected]
    ok = True
    try:
        ChannelFactoryInitialize(0, args.iface)
        watches = [Watch(s) for s in found]
        if not wait_states(watches):
            print("NG: detected, but no state received (" + ", ".join(SIDE_LABEL[w.side] for w in watches if not w.fresh()) + ")")
            return 1
        time.sleep(2.0 if not move else 0.5)
        for w in watches:
            print("  " + w.line(), flush=True)
        rec = Recorder(op, args.side, watches) if move else None
        if move and op == "grasp":
            try:
                print(f"Grasp test (strength {STRENGTH_LABEL[args.strength]}, speed {SPEED_LABEL[args.speed]}): open -> prepare -> close (up to {args.squeeze} rad past contact)"
                      f" -> hold {args.hold:.0f} s -> open", flush=True)
                ok &= grasp(watches, rec, args.squeeze, args.hold, SPEED[args.speed])
            finally:
                rec.close()
        elif move and op == "alt":
            bad = init_problems(watches)
            for w in bad:
                print(f"  Init NG {SIDE_LABEL[w.side]}: q {w.q:.3f} (allowed {INIT_Q_MIN} to {INIT_Q_MAX}), MError {w.merror:#x}, temperature {w.temp} C", flush=True)
            if bad:
                rec.close()
                print("NG: init check failed, so nothing was moved. For MError 0x8, unplug and replug the box AC adapter. If q is out of range, check the calibration")
                return 1
            print(f"Init OK: state received, MError 0, angle and temperature in range ({', '.join(SIDE_LABEL[w.side] for w in watches)})", flush=True)
            print(f"Alternating open/close (strength {STRENGTH_LABEL[args.strength]}, speed {SPEED_LABEL[args.speed]}, {args.rounds} round(s)): right full open -> full close, left full open -> full close", flush=True)
            for r in range(args.rounds):
                for w in watches:
                    rec.phase = f"{w.side}_open{r}"
                    a = move_to([w], OPEN_DEFAULT, "to full open", args.squeeze, SPEED[args.speed])
                    rec.phase = f"{w.side}_close{r}"
                    b = move_to([w], CLOSED_DEFAULT, "to full close", args.squeeze, SPEED[args.speed])
                    ok &= a[w.side][2] and b[w.side][2]
            rec.phase = "end"
            brake(watches)
            rec.close()
        elif move:
            print(f"Open/close test (strength {STRENGTH_LABEL[args.strength]}, speed {SPEED_LABEL[args.speed]}): close fully -> open fully -> close fully (command {SPEED[args.speed]} rad/s, "
                  f"up to {args.squeeze} rad ahead of the measured angle)", flush=True)
            rec.phase = "close1"
            a = move_to(watches, CLOSED_DEFAULT, "to close", args.squeeze, SPEED[args.speed])
            rec.phase = "open"
            b = move_to(watches, OPEN_DEFAULT, "to open", args.squeeze, SPEED[args.speed])
            rec.phase = "close2"
            c = move_to(watches, CLOSED_DEFAULT, "to close", args.squeeze, SPEED[args.speed])
            rec.phase = "end"
            brake(watches)
            rec.close()
            for w in watches:
                s = w.side
                reached = a[s][2] and b[s][2] and c[s][2]
                ok &= reached
                print(f"  {SIDE_LABEL[s]}: open {b[s][0]:.1f} s (fully open {b[s][1]:.3f}), close {c[s][0]:.1f} s (fully closed {c[s][1]:.3f}), "
                      f"max temperature {w.temp_max} C, MError {sorted(hex(x) for x in w.merrors)}", flush=True)
        bad_me = [w for w in watches if any(w.merrors)]
        ok &= not bad_me
    finally:
        hs.stop()
    missing = [SIDE_LABEL[s] for s in sides if s not in found]
    tail = (f". Not detected: {', '.join(missing)}" if missing else "") + \
        (f". MError present: {', '.join(SIDE_LABEL[w.side] for w in bad_me)} (power-cycling 24 V can clear it)" if bad_me else "")
    what = {"grasp": "grasp test", "test": "open/close test", "alt": "alternating open/close"}.get(op, "open/close test") if move else "inspection"
    print(f"{'OK' if ok and not missing else 'NG'}: {what} ({', '.join(SIDE_LABEL[s] for s in found)}){tail}. Hand server stopped")
    return 0 if ok and not missing else 1


def run_calibrate(args) -> int:
    binary = os.path.expanduser(args.server_bin)
    env = dict(os.environ, DEX1_PORTS=ports_spec(args.side))
    p = subprocess.Popen([binary, "-c", "-n", args.iface], cwd=os.path.dirname(binary), env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines, result = [], None
    t0 = time.monotonic()

    def reader():
        for raw in p.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            if "SerialPort::recv" in line or "does not reply" in line:
                continue
            lines.append(line)
    threading.Thread(target=reader, daemon=True).start()
    sent = 0                                       # With both hands, the server prompts one hand at a time. Send 's' at each prompt
    while time.monotonic() - t0 < CALIB_TIMEOUT_S and p.poll() is None:
        text = "\n".join(lines)
        if text.count("Please manually close") > sent:
            p.stdin.write(b"s\n")
            p.stdin.flush()
            sent += 1
            print(f"Calibration: sent 's' for hand {sent}", flush=True)
        if "calibration failed" in text or "Motors not found" in text:
            result = False
        if "Calibration process completed" in text:
            if result is None:
                result = text.count("calibration successful") == sent and sent > 0
            break
        time.sleep(0.1)
    time.sleep(0.5)
    # The server exits(0) right after calibration, and the wait loop above exits on p.poll(), possibly before the last line (completed) is read.
    # Judge again on the full text after it ends
    text = "\n".join(lines)
    if result is None and "Calibration process completed" in text:
        result = sent > 0 and text.count("calibration successful") == sent and "calibration failed" not in text
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
    for l in lines:                                  # Print everything so per-hand results are visible (the last few lines alone can hide a first-hand failure)
        if l.strip():
            print("  " + l)
    per = []                                         # Collect the server's "Motor <id> calibration successful/failed." lines in order (right, then left)
    for l in lines:
        if "calibration successful" in l:
            per.append("success")
        elif "calibration failed" in l:
            per.append("failed")
    order = {"both": ["Right (CH1)", "Left (CH2)"], "right": ["Right (CH1)"], "left": ["Left (CH2)"]}[args.side]
    if per:
        print("  Per hand: " + ", ".join(f"{n} {r}" for n, r in zip(order, per)), flush=True)
    if result is None:
        print(f"NG: no calibration result ({CALIB_TIMEOUT_S:.0f} s; the hand may not be detected. Check 24 V and USB)")
        return 1
    if not result:
        failed = [n for n, r in zip(order, per) if r == "failed"]
        print(f"NG: calibration failed ({', '.join(failed) or 'see the output above'}). A hand with MError may not calibrate. Power-cycle 24 V, "
              "confirm MError 0x0 with inspect, then retry")
        return 1
    print(f"OK: wrote the zero point for {SIDE_LABEL[args.side]} ({sent} hand(s)). Running inspect while still closed should show q near 0. Next, check the range with the open/close test")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("op", choices=["inspect", "test", "alt", "grasp", "calibrate"])
    ap.add_argument("--strength", choices=list(STRENGTH), default="mid", help="strength: weak 0.1 / mid 0.5 / strong 1.0 rad (open/close and grasp tests)")
    ap.add_argument("--speed", choices=list(SPEED), default="weak", help="speed: weak 1.8 / mid 3.6 / strong 5.0 rad/s (open/close and grasp tests)")
    ap.add_argument("--squeeze", type=float, default=None, help="strength in rad directly (0.1 to 1.0; overrides --strength)")
    ap.add_argument("--hold", type=float, default=5.0, help="grasp: seconds to hold (1 to 15)")
    ap.add_argument("--rounds", type=int, default=1, help="alt: how many times to repeat right -> left (1 to 3)")
    ap.add_argument("--side", choices=["both", "right", "left"], default="both")
    ap.add_argument("--iface", default="eth0")
    ap.add_argument("--server-bin", default=SERVER_BIN_DEFAULT)
    args = ap.parse_args()
    sides = HAND_SIDES[args.side]
    gone = [f"{SIDE_LABEL[x]} {HAND_PORTS[x]}" for x in sides if not os.path.exists(HAND_PORTS[x])]
    if gone and (args.op == "calibrate" or len(gone) == len(sides)):
        print(f"NG: gripper box USB not visible ({', '.join(gone)}). Plug the box USB into the operator PC and apply 24 V")
        return 1
    busy = other_servers()
    if busy:
        print(f"NG: another hand server is running (PID {', '.join(busy)}). Stop the standalone gripper tool or teleop first")
        return 2
    if args.op == "calibrate":
        return run_calibrate(args)
    if args.squeeze is None:
        args.squeeze = STRENGTH[args.strength]
    if not (0.1 <= args.squeeze <= 1.0 and 1.0 <= args.hold <= 15.0 and 1 <= args.rounds <= 3):
        print("NG: --squeeze must be 0.1 to 1.0, --hold 1 to 15, --rounds 1 to 3")
        return 2
    return run_inspect_or_test(args, move=args.op in ("test", "alt", "grasp"), op=args.op)


if __name__ == "__main__":
    sys.exit(main())
