#!/usr/bin/env python3
"""Launch teleop the moment damping (arm motors energized) is detected.

    python launch_on_damping.py \\
        --iface <wired-iface> --arm G1_29 --log ~/teleop.log

Why this is needed:
  - teleop refuses to start while the arm motors are disabled (mode=0)
  - Damping can only be entered with the remote controller and times out. Waiting for a person
    to see it and type a command wastes the energized window, so launch on detection

Checked before launching (nothing starts if any is missing):
  - the state-watchdog patch is applied
  - the IK cache exists (otherwise the first run stalls for about a minute and damping times out)
  - teleop is not already running
  - rt/lowstate is arriving and nobody is sending rt/lowcmd (ai has been released)

Launches: g1tc_teleop.py (arm + gripper) [extra args after --]
With --ipc the r/q keys are unavailable; send start and stop with teleop_cmd.py.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import g1_lowstate as gl
import prebuild_ik_cache
import state_watchdog_patch

TELEOP_PROCESS = "teleop_hand_and_arm.py"
# Log line printed when teleop starts accepting IPC (xr_teleoperate teleop/utils/ipc.py)
IPC_READY_LOG = "[IPC_Server] Listening to Data"
G1TC_PY = Path(os.environ.get("G1TC_PY") or sys.executable)
G1TC_TELEOP = Path(__file__).resolve().parent / "g1tc_teleop.py"
POLL_S = 0.05
ZERO_TORQUE_STABLE_S = 2.0   # launch once the zero-torque debug state lasts this long
HZ_WINDOW_S = 1.0


def preflight(args: argparse.Namespace) -> list[str]:
    """Static checks before launch. Return a list of problems (empty means OK)."""
    problems = []
    for f in (G1TC_PY, G1TC_TELEOP):
        if not f.is_file():
            problems.append(f"Required file is missing: {f}")
    if not state_watchdog_patch.is_applied(args.xr_dir):
        problems.append("state-watchdog patch is not applied (apply patches/xr_teleoperate-*.patch or run state_watchdog_patch.py)")
    cache = prebuild_ik_cache.cache_path(args.xr_dir, args.arm)
    if not cache.is_file():
        problems.append(f"IK cache is missing: {cache} (run prebuild_ik_cache.py)")
    running = subprocess.run(["pgrep", "-f", f"{TELEOP_PROCESS}|g1tc_teleop.py|quest_gripper.py"], capture_output=True, text=True)
    if running.stdout.strip():
        problems.append(f"teleop or the gripper process is already running (pid {running.stdout.split()}). Stop it with teleop_cmd.py stop / "
                        f"quest_gripper_cmd.py stop")
    return problems


def wait_damping(w: gl.LowStateWatcher, args: argparse.Namespace) -> bool:
    """Wait for the arms to be energized and rt/lowcmd to be free. Return True when found."""
    t0 = time.monotonic()
    tw, cw, hz, last = t0, w.lowcmd_count(), 0.0, None
    zt_since = None
    while time.monotonic() - t0 < args.wait_s:
        now = time.monotonic()
        if now - tw >= HZ_WINDOW_S:
            hz, tw, cw = (w.lowcmd_count() - cw) / (now - tw), now, w.lowcmd_count()
        age = w.state_age()
        if age is None or age > args.state_timeout_s:
            print(f"[launch] ❌ rt/lowstate lost ({age} s). Check the wired link")
            return False
        modes, busy = w.arm_modes(), hz > gl.LOWCMD_BUSY_HZ
        if (tuple(modes), busy) != last:
            print(f"[launch] t={now - t0:6.1f}s arm mode={modes} rt/lowcmd={'in use' if busy else 'free'}"
                  f" ({hz:.0f} Hz)", flush=True)
            last = (tuple(modes), busy)
        if modes == [gl.MODE_ENABLED] and not busy:
            print(f"[launch] Damping detected t={now - t0:.1f}s -> launching teleop", flush=True)
            return True
        # Extended launch: in debug mode (after ai is released) the arms can drop to zero torque (mode=0) and some robots cannot be put into
        # damping with the remote. Launch once rt/lowcmd stays free for ZERO_TORQUE_STABLE_S. Teleop enables the arm motors with its own
        # commands and moves them to the zero pose (arms down, like relaxed hanging arms) with safe-startup (2 rad/s).
        if getattr(args, "allow_zero_torque", False) and not busy and modes and all(m != gl.MODE_ENABLED for m in modes):
            if zt_since is None:
                zt_since = now
            elif now - zt_since >= ZERO_TORQUE_STABLE_S:
                print(f"[launch] Debug state, zero torque (arm mode={modes}, rt/lowcmd free) held for {ZERO_TORQUE_STABLE_S:.0f} s"
                      f" t={now - t0:.1f}s -> launching teleop (arms move slowly to the zero pose)", flush=True)
                return True
        else:
            zt_since = None
        time.sleep(POLL_S)
    print(f"[launch] ❌ Damping not detected after waiting {args.wait_s} s")
    return False


def launch(args: argparse.Namespace) -> int:
    """Start g1tc_teleop.py and wait until IPC begins accepting."""
    # Runs the upstream arm script teleop_hand_and_arm.py; the passthrough display and the gripper (Dex1) controller are replaced by the extended versions
    cmd = [str(G1TC_PY), str(G1TC_TELEOP), "--network-interface", args.iface, "--xr-dir", str(args.xr_dir),
           *(["--motion"] if args.motion else []), *args.extra]
    t0 = time.monotonic()
    with open(args.log, "ab") as fh:
        proc = subprocess.Popen(cmd, cwd=args.xr_dir, stdout=fh, stderr=fh, stdin=subprocess.DEVNULL,
                                start_new_session=True)
    print(f"[launch] Started pid={proc.pid}: {' '.join(cmd)}\n[launch] Log: {args.log}", flush=True)
    while time.monotonic() - t0 < args.ready_timeout_s:
        if proc.poll() is not None:
            print(f"[launch] ❌ teleop exited (exit code {proc.returncode}). Check the log: {args.log}")
            return 1
        text = args.log.read_text(encoding="utf-8", errors="replace")
        if IPC_READY_LOG in text:
            print(f"[launch] ✅ teleop accepting IPC ({time.monotonic() - t0:.1f} s after launch)")
            urls = [l.strip() for l in text.splitlines() if "https://" in l and ":8012" in l]
            if urls:
                print(f"[launch] URL to open on Quest: {urls[-1]}")
            return 0
        time.sleep(POLL_S * 4)
    print(f"[launch] ❌ IPC not accepting after {args.ready_timeout_s} s. Send teleop_cmd.py stop and check the log")
    return 1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--iface", required=True, help="wired interface connected to the robot")
    p.add_argument("--arm", choices=sorted(prebuild_ik_cache.ARMS), required=True)
    p.add_argument("--xr-dir", type=Path, default=Path.home() / "g1-teleop-console" / "xr_teleoperate")
    p.add_argument("--log", type=Path, default=Path.cwd() / "teleop.log")
    p.add_argument("--wait-s", type=float, default=600.0, help="max seconds to wait for damping")
    p.add_argument("--state-timeout-s", type=float, default=25.0, help="max seconds to wait for rt/lowstate")
    p.add_argument("--ready-timeout-s", type=float, default=90.0, help="max seconds from launch to IPC accepting")
    p.add_argument("--motion", action="store_true",
                   help="Launch while standing (on top of the stock motion controller ai, via rt/arm_sdk). Verifies ai is running and launches without waiting")
    p.add_argument("--allow-zero-torque", action="store_true",
                   help="(always on) launch even if the arms stay at zero torque (mode=0) in debug state, as long as rt/lowcmd is free")
    p.add_argument("extra", nargs="*", help="arguments after -- are passed through to g1tc_teleop.py")
    args = p.parse_args()
    args.allow_zero_torque = True
    for name in ("xr_dir", "log"):
        setattr(args, name, getattr(args, name).expanduser().resolve())
    return args


def main() -> int:
    args = parse_args()
    problems = preflight(args)
    if problems:
        print("[launch] ❌ Not launching:\n" + "\n".join(f"  - {x}" for x in problems))
        return 1
    w = gl.LowStateWatcher(args.iface)
    if not w.wait_first(args.state_timeout_s):
        print(f"[launch] ❌ No rt/lowstate for {args.state_timeout_s} s. Check the wired link and iface")
        return 1
    if args.motion:
        # Standing: requires the stock motion controller to be running (rt/lowcmd flowing). Does not wait for damping
        if w.lowcmd_hz(HZ_WINDOW_S) <= gl.LOWCMD_BUSY_HZ:
            print("[launch] ❌ The stock motion controller (ai) is not running (debug mode). Standing mode is unavailable. Use the hanging launch")
            return 1
        time.sleep(0.2)
        ok, why = w.standing()
        if not ok:
            print(f"[launch] ❌ {why}")
            return 1
        print(f"[launch] Stock motion controller running, {why} -> launching teleop in standing mode (rt/arm_sdk)", flush=True)
        return launch(args)
    if w.lowcmd_hz(HZ_WINDOW_S) > gl.LOWCMD_BUSY_HZ:
        print("[launch] ❌ Someone is sending rt/lowcmd (ai is running). Release it with mode_check.py --release first")
        return 1
    if args.allow_zero_torque:
        print(f"[launch] Waiting. Will launch on damping, or once the zero-torque debug state lasts {ZERO_TORQUE_STABLE_S:.0f} s.", flush=True)
    else:
        print("[launch] Waiting. Put the robot into damping with the remote.", flush=True)
    if not wait_damping(w, args):
        return 2
    return launch(args)


if __name__ == "__main__":
    sys.exit(main())
