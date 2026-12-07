#!/usr/bin/env python3
"""Fake G1 for testing without a robot: publishes rt/lowstate, listens to rt/lowcmd (or rt/arm_sdk), prints a summary.

NOT a model of the real robot. Joints follow the commanded q instantly; timing, noise and the MotionSwitcher are not modelled.
It only shows that DDS wiring and the arm controller's send/stop logic work on this OS.

    mock_robot.py --iface lo --duration 6                       # Linux
    mock_robot.py --iface lo0 --duration 6 --stop-state-after 2 # macOS; lowstate stops after 2 s (watchdog test)
"""
import argparse
import json
import sys
import threading
import time

STATE_HZ = 500
NUM_MOTORS = 35
ARM_IDS = tuple(range(15, 29))   # G1 29-DoF arm joints (shoulder to wrist, both sides)
MODE_MACHINE = 5


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", required=True)
    ap.add_argument("--duration", type=float, default=6.0)
    ap.add_argument("--stop-state-after", type=float, default=None, help="stop publishing rt/lowstate after this many seconds")
    ap.add_argument("--topic", default="rt/lowcmd", choices=["rt/lowcmd", "rt/arm_sdk"])
    a = ap.parse_args()

    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher, ChannelSubscriber
    from unitree_sdk2py.idl.default import unitree_hg_msg_dds__LowState_
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, LowState_
    from unitree_sdk2py.utils.crc import CRC

    ChannelFactoryInitialize(0, a.iface)
    pub = ChannelPublisher("rt/lowstate", LowState_)
    pub.Init()
    sub = ChannelSubscriber(a.topic, LowCmd_)
    sub.Init()
    st = unitree_hg_msg_dds__LowState_()
    st.mode_machine = MODE_MACHINE
    crc = CRC()
    seen = {"n": 0, "bad_crc": 0, "first": None, "last": None, "t0": None, "t1": None}
    q_now = [0.0] * NUM_MOTORS
    lock = threading.Lock()

    def reader():
        while True:
            m = sub.Read(1)
            if m is None:
                continue
            now = time.time()
            ok = m.crc == crc.Crc(m)
            with lock:
                seen["n"] += 1
                seen["bad_crc"] += 0 if ok else 1
                seen["t0"] = seen["t0"] or now
                seen["t1"] = now
                cmd = {i: (m.motor_cmd[i].q, m.motor_cmd[i].kp) for i in ARM_IDS}
                seen["first"] = seen["first"] or cmd
                seen["last"] = cmd
                for i in range(NUM_MOTORS):
                    q_now[i] = m.motor_cmd[i].q

    threading.Thread(target=reader, daemon=True).start()
    t_start = time.time()
    while time.time() - t_start < a.duration:
        if a.stop_state_after is None or time.time() - t_start < a.stop_state_after:
            with lock:
                for i in range(NUM_MOTORS):
                    st.motor_state[i].q = q_now[i]
            pub.Write(st)
        time.sleep(1.0 / STATE_HZ)
    with lock:
        span = (seen["t1"] - seen["t0"]) if seen["n"] > 1 else 0.0
        out = {"lowcmd_msgs": seen["n"], "bad_crc": seen["bad_crc"], "rate_hz": round(seen["n"] / span, 1) if span else 0.0,
               "arm_first": seen["first"], "arm_last": seen["last"]}
    print("MOCK_SUMMARY " + json.dumps(out, default=str), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
