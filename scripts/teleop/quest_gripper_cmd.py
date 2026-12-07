#!/usr/bin/env python3
"""Send state changes to quest_gripper.py from a terminal (replaces the Quest A/B buttons).

    <g1tc python> scripts/teleop/quest_gripper_cmd.py status    # read one state (ARMED / STOP / READY / q / trig)
    <g1tc python> scripts/teleop/quest_gripper_cmd.py arm       # SAFE -> ARMED (start following the trigger)
    <g1tc python> scripts/teleop/quest_gripper_cmd.py disarm    # ARMED -> SAFE (hold the current angle)
    <g1tc python> scripts/teleop/quest_gripper_cmd.py stop      # BRAKE and exit
    <g1tc python> scripts/teleop/quest_gripper_cmd.py invert    # toggle trigger direction (pull = close <-> open)
    <g1tc python> scripts/teleop/quest_gripper_cmd.py hand right # start the hand server for the right hand (both|right|left|none)

From another PC, run the same thing with `ssh <operator PC> '<command above>'`.
The protocol is the same ZMQ REQ/REP + PUB as teleop_cmd.py (xr_teleoperate --ipc). The endpoints have different names, so it does not mix with arm teleop running at the same time.
Exit code 2 if there is no reply within --timeout-s seconds. arm is not sent while no Quest data has arrived (READY=False) unless --force is given.
"""
import argparse
import sys
import uuid

import zmq

IPC_PREFIX = "@" if sys.platform == "linux" else "/tmp/"   # "@" = Linux abstract socket; macOS has none, so use a file in /tmp
DATA_ENDPOINT = f"ipc://{IPC_PREFIX}g1tc_gripper_data.ipc"
HB_ENDPOINT = f"ipc://{IPC_PREFIX}g1tc_gripper_hb.ipc"
COMMANDS = {"arm": "CMD_ARM", "disarm": "CMD_DISARM", "stop": "CMD_STOP", "invert": "CMD_INVERT",
            "hand": None}   # hand <both|right|left|none> -> CMD_HAND_<...> (start / switch / stop the hand server)
EXIT_OK, EXIT_REFUSED, EXIT_TIMEOUT = 0, 1, 2


def read_heartbeat(timeout_s: float):
    ctx = zmq.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.LINGER, 0)
    sub.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    sub.setsockopt_string(zmq.SUBSCRIBE, "")
    sub.connect(HB_ENDPOINT)
    try:
        return sub.recv_json()
    except zmq.Again:
        return None
    finally:
        sub.close()


def send(cmd: str, timeout_s: float):
    ctx = zmq.Context.instance()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, int(timeout_s * 1000))
    req.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    req.connect(DATA_ENDPOINT)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": cmd})
        return req.recv_json()
    except zmq.Again:
        return None
    finally:
        req.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["status", *COMMANDS])
    ap.add_argument("selection", nargs="?", choices=["both", "right", "left", "none"], help="hand to use with the hand command")
    ap.add_argument("--timeout-s", type=float, default=3.0)
    ap.add_argument("--force", action="store_true", help="send arm even when READY=False")
    args = ap.parse_args()
    if args.command == "hand" and not args.selection:
        ap.error("hand requires one of both|right|left|none")

    hb = read_heartbeat(args.timeout_s)
    if hb is None:
        print("[cmd] No state from quest_gripper.py (not running, or started with --no-ipc)")
        return EXIT_TIMEOUT
    mode = "STOP" if hb.get("STOP") else ("ARMED" if hb.get("ARMED") else "SAFE")
    print(f"[cmd] state {mode}  READY={hb.get('READY')}  invert={hb.get('invert')}  hand={hb.get('hand')} detected={hb.get('detected')}  q={hb.get('q')}  trig={hb.get('trig')}")
    if hb.get("server"):
        print(f"[cmd] {hb['server']}")
    if args.command == "status":
        return EXIT_OK
    if args.command == "arm" and not hb.get("READY") and not args.force:
        print("[cmd] No Quest data yet (READY=False). Not sending. Use --force to send anyway")
        return EXIT_REFUSED
    cmd = f"CMD_HAND_{args.selection.upper()}" if args.command == "hand" else COMMANDS[args.command]
    rep = send(cmd, args.timeout_s)
    if rep is None:
        print("[cmd] No reply")
        return EXIT_TIMEOUT
    print(f"[cmd] {args.command}: {rep.get('status')} {rep.get('msg')}")
    return EXIT_OK if rep.get("status") == "ok" else EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
