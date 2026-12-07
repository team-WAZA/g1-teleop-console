#!/usr/bin/env python3
"""Send start / stop / record to a teleop launched with --ipc (replaces the r / q / s keys).

    PY=python
    $PY teleop_cmd.py status                    # just show the teleop state
    $PY teleop_cmd.py start --iface <wired iface>   # start tracking (r)
    $PY teleop_cmd.py stop                      # quit (q); the arms return to the initial pose in about 5 s, then it exits
    $PY teleop_cmd.py record                    # start / save recording (s); only if launched with --record

Before sending start, this checks the following and refuses if any fails:
  1. teleop responds (heartbeat) and is not tracking yet
  2. the arm motors are powered (mode=[1])
  3. the operator typed yes after aligning the controllers with the arms' current position and orientation
  4. power did not drop while waiting for the input (check 2 again)

Any command fails with exit code 2 if there is no response within --timeout-s seconds.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
import uuid
from typing import Any

import zmq

# Endpoints from xr_teleoperate teleop/utils/ipc.py
IPC_PREFIX = "@" if sys.platform == "linux" else "/tmp/"   # must match the patched teleop/utils/ipc.py
DATA_ENDPOINT = f"ipc://{IPC_PREFIX}xr_teleoperate_data.ipc"
HB_ENDPOINT = f"ipc://{IPC_PREFIX}xr_teleoperate_hb.ipc"
COMMANDS = {"start": "CMD_START", "stop": "CMD_STOP", "record": "CMD_RECORD_TOGGLE"}
TELEOP_PROCESS = "teleop_hand_and_arm.py"
CONFIRM_WORD = "yes"

EXIT_OK, EXIT_REFUSED, EXIT_TIMEOUT = 0, 1, 2


def read_heartbeat(endpoint: str, timeout_s: float) -> dict[str, Any] | None:
    """Read one teleop heartbeat (START / STOP / READY / RECORD_RUNNING)."""
    ctx = zmq.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.LINGER, 0)
    sub.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    sub.setsockopt_string(zmq.SUBSCRIBE, "")
    sub.connect(endpoint)
    try:
        return sub.recv_json()
    except zmq.Again:
        return None
    finally:
        sub.close()


def send(endpoint: str, cmd: str, timeout_s: float) -> dict[str, Any] | None:
    """Send one command and return the reply, or None on timeout."""
    ctx = zmq.Context.instance()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, int(timeout_s * 1000))
    req.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    req.connect(endpoint)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": cmd})
        return req.recv_json()
    except zmq.Again:
        return None
    finally:
        req.close()


def arm_enabled(watcher: Any, state_timeout_s: float) -> tuple[bool, str]:
    """Whether the arm motors are powered (including rt/lowstate being fresh)."""
    import g1_lowstate as gl

    age = watcher.state_age()
    if age is None or age > state_timeout_s:
        return False, f"rt/lowstate not received (age: {age} s)"
    modes = watcher.arm_modes()
    if modes != [gl.MODE_ENABLED]:
        return False, f"arm mode={modes} (not powered)"
    return True, f"arm mode={modes}"


def guard_start(args: argparse.Namespace, hb: dict[str, Any]) -> bool:
    """Check whether start may be sent."""
    import g1_lowstate as gl

    if hb.get("START"):
        print("[cmd] Already tracking. Not sending")
        return False
    if not hb.get("READY"):
        print("[cmd] teleop is still preparing (READY=False). Wait a moment and retry")
        return False
    watcher = gl.LowStateWatcher(args.iface)
    if not watcher.wait_first(args.timeout_s):
        print(f"[cmd] No rt/lowstate for {args.timeout_s} s. Not sending")
        return False
    ok, why = arm_enabled(watcher, args.timeout_s)
    print(f"[cmd] {why}")
    if not ok:
        print("[cmd] Damping has dropped. Not sending. Run stop, then start again from damping")
        return False
    print("[cmd] Press \"Pass-through\" on the Quest and align the controllers with the G1 arms' current position and orientation.")
    print(f"[cmd] When aligned, type {CONFIRM_WORD} (anything else aborts): ", end="", flush=True)
    if sys.stdin.readline().strip() != CONFIRM_WORD:
        print("[cmd] Aborted")
        return False
    ok, why = arm_enabled(watcher, args.timeout_s)
    print(f"[cmd] Check just before sending: {why}")
    if not ok:
        print("[cmd] Damping dropped while aligning. Not sending. Run stop, then start again from damping")
    return ok


def wait_exit(timeout_s: float) -> bool:
    """Wait for the teleop process to exit."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        r = subprocess.run(["pgrep", "-f", TELEOP_PROCESS], capture_output=True, text=True)
        if not r.stdout.strip():
            return True
        time.sleep(0.5)
    return False


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["status", *COMMANDS])
    p.add_argument("--iface", help="wired interface (required for start)")
    p.add_argument("--timeout-s", type=float, default=3.0, help="max seconds to wait for a reply or state report")
    p.add_argument("--exit-timeout-s", type=float, default=30.0, help="max seconds to wait for the process to exit after stop")
    p.add_argument("--data-endpoint", default=DATA_ENDPOINT)
    p.add_argument("--hb-endpoint", default=HB_ENDPOINT)
    args = p.parse_args()
    if args.action == "start" and not args.iface:
        p.error("start requires --iface (to verify the arm motors are powered)")
    return args


def main() -> int:
    args = parse_args()
    hb = read_heartbeat(args.hb_endpoint, args.timeout_s)
    if hb is None:
        print(f"[cmd] No response from teleop for {args.timeout_s} s (not running or hung)")
        return EXIT_TIMEOUT
    print(f"[cmd] teleop state: {hb}")
    if args.action == "status":
        return EXIT_OK
    if args.action == "start" and not guard_start(args, hb):
        return EXIT_REFUSED
    if args.action == "record" and not hb.get("START"):
        print("[cmd] Recording only works after tracking has started (start)")
        return EXIT_REFUSED

    reply = send(args.data_endpoint, COMMANDS[args.action], args.timeout_s)
    if reply is None:
        print(f"[cmd] NG: no reply in {args.timeout_s} s. teleop may be hung")
        return EXIT_TIMEOUT
    if reply.get("status") != "ok":
        print(f"[cmd] NG: rejected: {reply}")
        return EXIT_REFUSED
    print(f"[cmd] OK: {COMMANDS[args.action]} accepted")
    if args.action == "stop":
        if not wait_exit(args.exit_timeout_s):
            print(f"[cmd] NG: teleop did not exit within {args.exit_timeout_s} s")
            return EXIT_TIMEOUT
        print("[cmd] OK: teleop exited")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
