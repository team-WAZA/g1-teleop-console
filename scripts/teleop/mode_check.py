#!/usr/bin/env python3
"""Inspect and switch the G1 arm command path (Unitree MotionSwitcher + rt/lowstate).

An arm only moves when all of these hold; a missing one fails silently:
  1. The command topic matches the robot state:
       motion controller running (e.g. "ai") -> rt/arm_sdk  (run teleop with --motion)
       controller released (debug state)     -> rt/lowcmd   (run teleop without --motion)
  2. The arm motors are enabled (rt/lowstate motor_state[].mode == 1).

Usage:
    mode_check.py --iface eth0                # human-readable report
    mode_check.py --iface eth0 --print        # one word: debug | <controller name> | unknown
    mode_check.py --iface eth0 --print-motors # one word: enabled | disabled | unknown
    mode_check.py --iface eth0 --release      # stop the motion controller (whole body goes limp)
    mode_check.py --iface eth0 --restore      # select the "ai" controller again

The output words "Released", "Already in debug state" and "Restored" are read by quest_launcher.py; keep them stable.
MotionSwitcher RPCs fail intermittently, so every call is retried.
"""
import argparse
import sys
import threading
import time

CHECK_ATTEMPTS = 6
RELEASE_ATTEMPTS = 8
RETRY_INTERVAL_S = 0.6
RPC_TIMEOUT_S = 5.0
STATE_WAIT_S = 5.0
RESTORE_NAME = "ai"
# Arm joints common to the 23-DoF and 29-DoF G1 (shoulder x3, elbow, wrist roll, both sides).
ARM_CORE = (15, 16, 17, 18, 19, 22, 23, 24, 25, 26)


def check_mode(msc, attempts=CHECK_ATTEMPTS, sleep=time.sleep):
    """Return the running controller name, "" if none is running, or None if it cannot be determined."""
    for _ in range(attempts):
        try:
            status, result = msc.CheckMode()
            if status == 0 and result is not None:
                return result.get("name") or ""
        except Exception:  # noqa: BLE001  (RPC errors are expected and retried)
            pass
        sleep(RETRY_INTERVAL_S)
    return None


def release(msc, attempts=RELEASE_ATTEMPTS, sleep=time.sleep):
    """Release the motion controller. Returns (ok, message)."""
    for _ in range(attempts):
        mode = check_mode(msc, attempts=1, sleep=sleep)
        if mode == "":
            return True, "Already in debug state"
        try:
            msc.ReleaseMode()
        except Exception:  # noqa: BLE001
            pass
        sleep(RETRY_INTERVAL_S)
        if check_mode(msc, attempts=2, sleep=sleep) == "":
            return True, "Released (debug state)"
    return False, "Could not release"


def restore(msc, name=RESTORE_NAME, attempts=RELEASE_ATTEMPTS, sleep=time.sleep):
    """Select the motion controller again. Returns (ok, message)."""
    for _ in range(attempts):
        try:
            msc.SelectMode(nameOrAlias=name)
        except Exception:  # noqa: BLE001
            pass
        sleep(RETRY_INTERVAL_S)
        if check_mode(msc, attempts=2, sleep=sleep) == name:
            return True, f"Restored {name}"
    return False, f"Could not restore {name}"


def motors_enabled(modes):
    """modes: {joint index: motor mode}. 'enabled' / 'disabled' / 'unknown'."""
    core = [modes[i] for i in ARM_CORE if i in modes]
    if not core:
        return "unknown"
    return "enabled" if all(m == 1 for m in core) else "disabled"


def read_motor_modes(wait_s=STATE_WAIT_S):
    from unitree_sdk2py.core.channel import ChannelSubscriber
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_
    box, ev = {}, threading.Event()

    def on_state(msg):
        box.update({i: m.mode for i, m in enumerate(msg.motor_state)})
        ev.set()

    sub = ChannelSubscriber("rt/lowstate", LowState_)
    sub.Init(on_state, 10)
    ev.wait(wait_s)
    sub.Close()
    return box


def make_switcher():
    from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient
    msc = MotionSwitcherClient()
    msc.SetTimeout(RPC_TIMEOUT_S)
    msc.Init()
    return msc


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--iface", required=True, help="wired network interface to the robot")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--print", dest="print_only", action="store_true")
    g.add_argument("--print-motors", action="store_true")
    g.add_argument("--release", action="store_true")
    g.add_argument("--restore", action="store_true")
    args = p.parse_args(argv)

    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    ChannelFactoryInitialize(0, args.iface)

    if args.print_motors:
        print(motors_enabled(read_motor_modes()))
        return 0
    msc = make_switcher()
    if args.release or args.restore:
        ok, msg = (release if args.release else restore)(msc)
        print(msg)
        return 0 if ok else 1
    mode = check_mode(msc)
    word = "unknown" if mode is None else ("debug" if mode == "" else mode)
    if args.print_only:
        print(word)
        return 0
    path = {"unknown": "unknown", "debug": "rt/lowcmd (without --motion)"}.get(word, "rt/arm_sdk (with --motion)")
    print(f"Motion controller: {word}\nCommand path: {path}\nArm motors: {motors_enabled(read_motor_modes())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
