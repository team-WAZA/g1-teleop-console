#!/usr/bin/env python3
"""Switch the G1 motion-control mode (the locomotion client's FSM id) once. Called by the launcher (quest_launcher.py).

  <g1tc python> scripts/teleop/g1_mode.py --iface eth0 --fsm <id>
  <g1tc python> scripts/teleop/g1_mode.py --iface eth0 --regular

Allowed ids (same as the named actions of unitree_sdk2 LocoClient):
  1 Damp / 0 ZeroTorque (whole body goes limp) / 3 Sit / 706 Squat2StandUp (squat <-> stand)
  4 ready mode (StandUp; SetFsmId(4) in the C++ SDK g1_loco_client.hpp; same as remote L2+Up)
  702 Lie2StandUp (stand up from lying) / 500 Start (begin motion control)
--regular runs the full sequence into Regular mode (same order as remote L2+Up -> R1+X):
  if in ZeroTorque (0), send Damp (1) first -> send ready mode (4) and wait up to 10 s until the stock leg kp is above 0 (standing)
  -> wait another 2 s -> send Regular mode (501) -> read the FSM id after 3 s.
  The SDK's Start() sends 500, but on a 29-DoF G1 (3-DoF waist) it was accepted with response 0 and the FSM stayed at 4.
  This matches 501 being Regular on 3-DoF-waist robots. Regular mode set from the remote also read 501.
  If already standing in ready mode (4), ready mode is not sent again.
  If already in 500 or 501, nothing is sent. If the state cannot be read or the robot does not stand, it stops there with NG (it does not go back to damping; the remote held by the safety operator does that).
After switching it waits 1.5 s and prints the id read back. Whole-body motion changes, so the caller (launcher) should get confirmation first.

--height (SetStandHeight, knee bend) was removed: in Regular mode on this robot the knees did not move even with response 0.
"""
import argparse
import sys
import time

ALLOWED = {4: "ready mode", 501: "Regular mode", 1: "Damp", 0: "ZeroTorque", 3: "Sit", 706: "Squat2StandUp", 702: "Lie2StandUp", 500: "Start"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", default="eth0")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--fsm", type=int)
    g.add_argument("--regular", action="store_true", help="go to Regular mode via ready mode, then motion-control start")
    args = ap.parse_args()
    if args.regular:
        return to_regular(args)
    if args.fsm not in ALLOWED:
        print(f"NG: id {args.fsm} is not allowed ({sorted(ALLOWED)})")
        return 2
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient
    ChannelFactoryInitialize(0, args.iface)
    c = LocoClient()
    c.SetTimeout(3.0)
    c.Init()
    code0, before = c.GetFsmId()
    code = c.SetFsmId(args.fsm)
    time.sleep(1.5)
    code1, after = c.GetFsmId()
    ok = code == 0
    print(f"{'OK' if ok else 'NG'}: sent {ALLOWED[args.fsm]} ({args.fsm}) (response {code}). Before {before if code0 == 0 else '?'} -> after {after if code1 == 0 else '?'}")
    return 0 if ok else 1


def to_regular(args) -> int:
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
    from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_
    ChannelFactoryInitialize(0, args.iface)
    box = {"c": None, "t": 0.0}

    def on_cmd(m):
        box["c"], box["t"] = m, time.time()
    ChannelSubscriber("rt/lowcmd", LowCmd_).Init(on_cmd, 10)
    c = LocoClient()
    c.SetTimeout(3.0)
    c.Init()

    def fsm():
        code, f = c.GetFsmId()
        return f if code == 0 else None

    def leg_kp():
        if box["c"] is None or time.time() - box["t"] > 0.5:
            return None
        return max(float(box["c"].motor_cmd[i].kp) for i in range(12))

    steps = []
    f0 = fsm()
    steps.append(f"current FSM {f0}")
    if f0 is None:
        print("NG: cannot read FSM (stock motion control is stopped, i.e. debug mode, or not connected to the G1). " + " / ".join(steps))
        return 1
    if f0 in (500, 501):
        print(f"OK: already in motion control (FSM {f0}). Nothing sent")
        return 0
    time.sleep(0.3)                                   # receive rt/lowcmd
    if f0 == 4 and (leg_kp() or 0) > 0:
        steps.append("already standing in ready mode")
    else:
        if f0 == 0:
            code = c.SetFsmId(1)
            steps.append(f"sent Damp (1) (response {code})")
            time.sleep(1.5)
        code = c.SetFsmId(4)
        steps.append(f"sent ready mode (4) (response {code})")
        if code != 0:
            print("NG: ready mode was not accepted. " + " / ".join(steps))
            return 1
    t0 = time.time()
    while time.time() - t0 < 10.0:
        kp = leg_kp()
        if kp is not None and kp > 0:
            break
        time.sleep(0.1)
    kp = leg_kp()
    steps.append(f"FSM {fsm()}, leg kp {kp if kp is not None else 'unreadable'}")
    if not kp:
        print("NG: not standing after 10 s (leg kp is 0). Motion-control start was not sent. " + " / ".join(steps))
        return 1
    time.sleep(2.0)
    code = c.SetFsmId(501)
    steps.append(f"sent Regular mode (501) (response {code})")
    time.sleep(3.0)
    f1 = fsm()
    steps.append(f"FSM {f1}")
    ok = code == 0 and f1 in (500, 501)
    print(f"{'OK' if ok else 'NG'}: " + ("entered Regular mode. " if f1 == 501 else ("entered motion control (FSM 500). " if f1 == 500 else "did not enter motion control. "))
          + " / ".join(steps))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
