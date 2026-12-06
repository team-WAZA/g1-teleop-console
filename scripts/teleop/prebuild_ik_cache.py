#!/usr/bin/env python3
"""Prebuild the inverse kinematics (IK) model cache. No robot needed.

    python prebuild_ik_cache.py --xr-dir ~/xr_teleoperate --arm G1_29

Why this is needed:
  xr_teleoperate rebuilds the IK model on first launch, which leaves a 29-DoF robot unresponsive for about a minute.
  Damping (motor power enabled from the remote) times out, so power can drop during that minute.
  The cache is g1_29_model_cache.pkl directly under teleop/ (g1_23_model_cache.pkl for G1_23).
  teleop is launched with teleop/ as the working directory, so the cache is created in the same place.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# Robot -> (IK class name, cache file name); values from xr_teleoperate robot_arm_ik.py
ARMS: dict[str, tuple[str, str]] = {
    "G1_29": ("G1_29_ArmIK", "g1_29_model_cache.pkl"),
    "G1_23": ("G1_23_ArmIK", "g1_23_model_cache.pkl"),
}


def cache_path(xr_dir: Path, arm: str) -> Path:
    """Cache location (also used by launch_on_damping.py)."""
    return xr_dir / "teleop" / ARMS[arm][1]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--xr-dir", type=Path, default=Path.home() / "xr_teleoperate")
    p.add_argument("--arm", choices=sorted(ARMS), required=True, help="robot DoF variant (same as G1_ARM in g1.env)")
    args = p.parse_args()

    xr_dir = args.xr_dir.expanduser().resolve()
    teleop_dir = xr_dir / "teleop"
    if not (teleop_dir / "robot_control" / "robot_arm_ik.py").is_file():
        print(f"[ik-cache] NG: xr_teleoperate not found: {xr_dir}")
        return 1
    target = cache_path(xr_dir, args.arm)
    existed = target.is_file()

    # robot_arm_ik.py opens the URDF and cache via paths relative to teleop/
    os.chdir(teleop_dir)
    sys.path.insert(0, str(xr_dir))
    from teleop.robot_control import robot_arm_ik  # noqa: E402

    t0 = time.monotonic()
    getattr(robot_arm_ik, ARMS[args.arm][0])()
    dt = time.monotonic() - t0

    if not target.is_file():
        print(f"[ik-cache] NG: cache was not created: {target}")
        return 1
    how = "loaded existing cache" if existed else "created cache"
    print(f"[ik-cache] OK: {how}: {target} ({target.stat().st_size} bytes, {dt:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
