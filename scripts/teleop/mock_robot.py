#!/usr/bin/env python3
"""Fake G1 for testing without a robot: publishes rt/lowstate, listens to rt/lowcmd (or rt/arm_sdk), prints a summary.

NOT a model of the real robot. Joints follow the commanded q instantly; timing, noise and the MotionSwitcher are not modelled.
It only shows that DDS wiring and the arm controller's send/stop logic work on this OS.

    mock_robot.py --iface lo --duration 6                       # Linux
    mock_robot.py --iface lo0 --duration 6 --stop-state-after 2 # macOS; lowstate stops after 2 s (watchdog test)
"""
import argparse
import json
import multiprocessing as mp
import os
import signal
import sys
import threading
import time

STATE_HZ = 500
NUM_MOTORS = 35
ARM_IDS = tuple(range(15, 29))   # G1 29-DoF arm joints (shoulder to wrist, both sides)
MODE_MACHINE = 5
CRC_CHECK_EVERY = 50   # the CRC is slow in Python; checking every message would starve the lowstate publisher (and trip the watchdog)


def publish_state(iface, q_shared, stop_after, duration, stop_evt, parent_pid):
    """Own process, so the Python lowcmd reader (GIL, CRC) can never delay rt/lowstate and trip the arm controller's 0.2 s watchdog."""
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher
    from unitree_sdk2py.idl.default import unitree_hg_msg_dds__LowState_
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_

    ChannelFactoryInitialize(0, iface)
    pub = ChannelPublisher("rt/lowstate", LowState_)
    pub.Init()
    st = unitree_hg_msg_dds__LowState_()
    st.mode_machine = MODE_MACHINE
    for i in range(NUM_MOTORS):
        st.motor_state[i].mode = 1      # motors enabled (mode_check.py reads this)
    t_start = time.time()
    tick = t_start
    while not stop_evt.is_set() and os.getppid() == parent_pid and time.time() - t_start < duration:
        if stop_after is None or time.time() - t_start < stop_after:
            for i in ARM_IDS:
                st.motor_state[i].q = q_shared[i]
            pub.Write(st)
        tick += 1.0 / STATE_HZ
        time.sleep(max(0.0, tick - time.time()))


def start_switcher(initial):
    """Serve the MotionSwitcher RPC (CheckMode / SelectMode / ReleaseMode) like the robot does. Returns the server."""
    from unitree_sdk2py.comm.motion_switcher.motion_switcher_api import (
        MOTION_SWITCHER_API_ID_CHECK_MODE, MOTION_SWITCHER_API_ID_RELEASE_MODE, MOTION_SWITCHER_API_ID_SELECT_MODE,
        MOTION_SWITCHER_API_VERSION, MOTION_SWITCHER_SERVICE_NAME)
    from unitree_sdk2py.rpc.server import Server

    cur = {"name": initial}

    class MockSwitcher(Server):
        def __init__(self):
            super().__init__(MOTION_SWITCHER_SERVICE_NAME)

        def Init(self):
            self._SetApiVersion(MOTION_SWITCHER_API_VERSION)
            self._RegistHandler(MOTION_SWITCHER_API_ID_CHECK_MODE, lambda _p: (0, json.dumps({"form": "0", "name": cur["name"]})), False)
            self._RegistHandler(MOTION_SWITCHER_API_ID_SELECT_MODE, self._select, False)
            self._RegistHandler(MOTION_SWITCHER_API_ID_RELEASE_MODE, self._release, False)

        def _select(self, param):
            cur["name"] = json.loads(param).get("name", "")
            return 0, ""

        def _release(self, _param):
            cur["name"] = ""
            return 0, ""

    srv = MockSwitcher()
    srv.Init()
    srv.Start()
    return srv


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", required=True)
    ap.add_argument("--duration", type=float, default=6.0)
    ap.add_argument("--stop-state-after", type=float, default=None, help="stop publishing rt/lowstate after this many seconds")
    ap.add_argument("--topic", default="rt/lowcmd", choices=["rt/lowcmd", "rt/arm_sdk"])
    ap.add_argument("--controller", default="ai", help='motion controller the fake MotionSwitcher reports at start ("" = released)')
    ap.add_argument("--no-switcher", action="store_true", help="do not serve the MotionSwitcher RPC")
    a = ap.parse_args()

    q_shared = mp.Array("d", NUM_MOTORS, lock=False)
    stop_evt = mp.Event()
    publisher = mp.Process(target=publish_state, args=(a.iface, q_shared, a.stop_state_after, a.duration, stop_evt, os.getpid()), daemon=True)
    publisher.start()      # before this process opens DDS

    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_
    from unitree_sdk2py.utils.crc import CRC

    ChannelFactoryInitialize(0, a.iface)
    if not a.no_switcher:
        start_switcher(a.controller)
    sub = ChannelSubscriber(a.topic, LowCmd_)
    sub.Init()
    crc = CRC()
    seen = {"n": 0, "bad_crc": 0, "first": None, "last": None, "t0": None, "t1": None}
    lock = threading.Lock()

    def reader():
        while True:
            m = sub.Read(1)
            if m is None:
                continue
            now = time.time()
            ok = seen['n'] % CRC_CHECK_EVERY != 0 or m.crc == crc.Crc(m)
            with lock:
                seen["n"] += 1
                seen["bad_crc"] += 0 if ok else 1
                seen["t0"] = seen["t0"] or now
                seen["t1"] = now
                cmd = {i: (m.motor_cmd[i].q, m.motor_cmd[i].kp) for i in ARM_IDS}
                seen["first"] = seen["first"] or cmd
                seen["last"] = cmd
                for i in ARM_IDS:
                    q_shared[i] = m.motor_cmd[i].q

    threading.Thread(target=reader, daemon=True).start()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())   # print the summary when asked to stop
    t_start = time.time()
    while time.time() - t_start < a.duration and not stop.is_set():
        time.sleep(0.05)
    stop_evt.set()
    publisher.join(timeout=3)
    with lock:
        span = (seen["t1"] - seen["t0"]) if seen["n"] > 1 else 0.0
        out = {"lowcmd_msgs": seen["n"], "bad_crc": seen["bad_crc"], "rate_hz": round(seen["n"] / span, 1) if span else 0.0,
               "arm_first": seen["first"], "arm_last": seen["last"]}
    print("MOCK_SUMMARY " + json.dumps(out, default=str), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
