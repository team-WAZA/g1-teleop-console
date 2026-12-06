#!/usr/bin/env python3
"""G1 state monitor (read-only). Runs as a child of the launcher (quest_launcher.py) and writes JSON every 0.5 s.

  <g1tc python> scripts/teleop/g1_monitor.py --iface eth0 [--out /tmp/g1tc_g1_state.json]

Collects:
  - Mode: the locomotion client's FSM id (GetFsmId, every 2 s) and the mode-switcher name (ai / debug, MotionSwitcher, every 5 s)
  - Standing or not: leg kp in rt/lowcmd (0 means damping or zero torque). rt/arm_sdk only works while standing
  - 29 motors: enabled (mode=1), temperature (larger of the two), voltage, error code (motorstate), estimated torque, angle
    Fault criteria: nonzero error code, not enabled (while most others are), temperature >= 70 C (warning) / >= 85 C (critical)
  - State-report rate and seconds since the last one
Sends nothing (RPC reads only). If the G1 is not connected, it waits until it is.
"""
import argparse
import json
import os
import threading
import time

NAMES = (["L_HipPitch", "L_HipRoll", "L_HipYaw", "L_Knee", "L_AnklePitch", "L_AnkleRoll",
          "R_HipPitch", "R_HipRoll", "R_HipYaw", "R_Knee", "R_AnklePitch", "R_AnkleRoll",
          "WaistYaw", "WaistRoll", "WaistPitch",
          "L_ShoulderPitch", "L_ShoulderRoll", "L_ShoulderYaw", "L_Elbow", "L_WristRoll", "L_WristPitch", "L_WristYaw",
          "R_ShoulderPitch", "R_ShoulderRoll", "R_ShoulderYaw", "R_Elbow", "R_WristRoll", "R_WristPitch", "R_WristYaw"])
# Mode names shown on screen (matching the G1 remote / app wording). 501 = Regular mode was read right after selecting Regular on the remote.
# The 500 and 801 mappings were not compared on hardware. When stock motion control is stopped (debug), the launcher shows "debug mode".
FSM_LABEL = {0: "Zero torque", 1: "Damping", 2: "Squat", 3: "Sit", 4: "Ready mode (lock stand)", 200: "Starting up",
             500: "Motion control", 501: "Regular mode", 702: "Getting up", 706: "Squat <-> stand up",
             801: "Running mode"}
TEMP_WARN, TEMP_BAD = 70, 85


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", default="eth0")
    ap.add_argument("--out", default="/tmp/g1tc_g1_state.json")
    args = ap.parse_args()

    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, LowState_

    while True:                                   # DDS init fails without the wired link; wait until it is connected
        try:
            ChannelFactoryInitialize(0, args.iface)
            break
        except Exception as e:  # noqa: BLE001
            write(args.out, {"ok": False, "error": f"cannot initialize DDS ({args.iface}): {e}", "t": time.time()})
            time.sleep(5)

    lock = threading.Lock()
    box = {"st": None, "st_t": 0.0, "n": 0, "cmd": None, "cmd_t": 0.0, "fsm": None, "fsm_t": 0.0, "msc": None, "msc_t": 0.0}

    def on_state(m):
        with lock:
            box["st"], box["st_t"] = m, time.time()
            box["n"] += 1

    def on_cmd(m):
        with lock:
            box["cmd"], box["cmd_t"] = m, time.time()

    ChannelSubscriber("rt/lowstate", LowState_).Init(on_state, 10)
    ChannelSubscriber("rt/lowcmd", LowCmd_).Init(on_cmd, 10)

    def rpc_loop():
        from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient
        loco = LocoClient()
        loco.SetTimeout(2.0)
        loco.Init()
        msc = None
        try:
            from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient
            msc = MotionSwitcherClient()
            msc.SetTimeout(2.0)
            msc.Init()
        except Exception:  # noqa: BLE001
            msc = None
        k = 0
        while True:
            try:
                code, fsm = loco.GetFsmId()
                with lock:
                    box["fsm"], box["fsm_t"] = (fsm if code == 0 else None), time.time()
            except Exception:  # noqa: BLE001
                pass
            if msc is not None and k % 3 == 0:
                try:
                    code, data = msc.CheckMode()
                    name = (data or {}).get("name") if code == 0 else None
                    with lock:
                        box["msc"], box["msc_t"] = (name if name else ("debug" if code == 0 else None)), time.time()
                except Exception:  # noqa: BLE001
                    pass
            k += 1
            time.sleep(2.0)

    threading.Thread(target=rpc_loop, daemon=True).start()

    last_n, last_t = 0, time.time()
    while True:
        time.sleep(0.5)
        now = time.time()
        with lock:
            st, st_t, n, cmd, cmd_t = box["st"], box["st_t"], box["n"], box["cmd"], box["cmd_t"]
            fsm, msc = box["fsm"], box["msc"]
        hz = (n - last_n) / max(1e-3, now - last_t)
        last_n, last_t = n, now
        snap = {"ok": st is not None and now - st_t < 1.0, "t": now, "state_age_s": (now - st_t) if st else None,
                "state_hz": round(hz), "fsm": fsm, "fsm_label": FSM_LABEL.get(fsm, f"unknown ({fsm})") if fsm is not None else None,
                "controller": msc}
        if cmd is not None and now - cmd_t < 1.0:
            kp = max(float(cmd.motor_cmd[i].kp) for i in range(12))
            kd = max(float(cmd.motor_cmd[i].kd) for i in range(12))
            snap["posture"] = "Standing" if kp > 0 else ("Damping" if kd > 0 else "Zero torque")
        else:
            snap["posture"] = "no stock command (debug mode or stopped)"
        motors = []
        if st is not None:
            enabled = sum(1 for i in range(29) if st.motor_state[i].mode == 1)
            for i in range(29):
                m = st.motor_state[i]
                temp = max(int(m.temperature[0]), int(m.temperature[1]))
                err = int(m.motorstate)
                issues = []
                if err != 0:
                    issues.append(f"error {err:#x}")
                if m.mode != 1 and enabled >= 20:
                    issues.append("disabled (dropped)")
                level = "bad" if (err != 0 or temp >= TEMP_BAD or (m.mode != 1 and enabled >= 20)) else ("warn" if temp >= TEMP_WARN else "ok")
                if temp >= TEMP_WARN:
                    issues.append(f"temperature {temp} C")
                motors.append({"i": i, "name": NAMES[i], "mode": int(m.mode), "temp": temp, "vol": round(float(m.vol), 1),
                               "err": err, "tau": round(float(m.tau_est), 2), "q": round(float(m.q), 3),
                               "level": level, "issues": issues})
            snap["enabled"] = enabled
        snap["motors"] = motors
        snap["bad"] = [m["name"] for m in motors if m["level"] == "bad"]
        write(args.out, snap)


def write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


if __name__ == "__main__":
    raise SystemExit(main())
