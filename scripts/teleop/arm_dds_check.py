#!/usr/bin/env python3
"""Check, without a robot, that the patched arm controller talks DDS and that the state watchdog stops it.

Starts mock_robot.py and runs xr_teleoperate's G1_29_ArmController (patched) against it, twice:
  A. normal: the controller must publish rt/lowcmd at about 250 Hz with valid CRC, and the arm q must move toward the target.
  B. lowstate stops after 2 s: the controller process must exit with code 1, print "[state-watchdog]", and its child process
     (a `sleep` standing in for the hand server) must be killed too.
Prints PASS/FAIL lines and exits 0 only if all pass.

    <g1tc python> scripts/teleop/arm_dds_check.py --iface lo --xr-dir ~/g1-teleop-console/xr_teleoperate   # macOS: --iface lo0
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET_RAD = 0.2        # first arm joint target; small, and nothing is attached
MIN_RATE_HZ = 150.0     # the controller loop targets 250 Hz; allow slack for a busy PC
CTRL_RUN_S = 4.0
MOCK_S = 7.0

CTRL_CODE = r"""
import subprocess, sys, time, numpy as np
sys.path.insert(0, sys.argv[1])
from unitree_sdk2py.core.channel import ChannelFactoryInitialize
ChannelFactoryInitialize(0, sys.argv[2])
from teleop.robot_control.robot_arm import G1_29_ArmController
c = G1_29_ArmController(motion_mode=False, simulation_mode=False)
child = subprocess.Popen(["sleep", "300"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)   # stands in for the Dex1 hand server
print("CHILD_PID", child.pid, flush=True)
c.set_arm_velocity_limit(30.0)
q = np.zeros(14); q[0] = %f
t0 = time.time()
while time.time() - t0 < %f:
    c.ctrl_dual_arm(q, np.zeros(14)); time.sleep(0.01)
print("CTRL_DONE", flush=True)
import os; child.kill(); os._exit(0)
""" % (TARGET_RAD, CTRL_RUN_S)


def run(iface, xr_dir, stop_after):
    mock_cmd = [sys.executable, "-u", os.path.join(HERE, "mock_robot.py"), "--iface", iface, "--duration", str(MOCK_S)]
    if stop_after is not None:
        mock_cmd += ["--stop-state-after", str(stop_after)]
    mock = subprocess.Popen(mock_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(1.5)
    ctrl = subprocess.Popen([sys.executable, "-u", "-c", CTRL_CODE, xr_dir, iface], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        cout, _ = ctrl.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        ctrl.kill()
        cout = ctrl.communicate()[0] + "\n(controller timed out)"
    mout, _ = mock.communicate(timeout=30)
    summary = next((json.loads(l.split(" ", 1)[1]) for l in mout.splitlines() if l.startswith("MOCK_SUMMARY ")), None)
    return ctrl.returncode, cout, summary


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    return cond


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", required=True, help="loopback name: lo (Linux) or lo0 (macOS)")
    ap.add_argument("--xr-dir", required=True, help="patched xr_teleoperate checkout")
    a = ap.parse_args()
    r = []
    rc, out, s = run(a.iface, a.xr_dir, None)
    print("-- A. normal run")
    r.append(check(rc == 0 and "CTRL_DONE" in out, f"A: controller started and finished (exit {rc})"))
    r.append(check(bool(s) and s["lowcmd_msgs"] > 0, "A: mock received rt/lowcmd"))
    if s and s["lowcmd_msgs"] > 0:
        r.append(check(s["bad_crc"] == 0, "A: every lowcmd has a valid CRC"))
        r.append(check(s["rate_hz"] >= MIN_RATE_HZ, f"A: lowcmd rate {s['rate_hz']} Hz >= {MIN_RATE_HZ}"))
        moved = s["arm_last"]["15"][0]
        r.append(check(abs(moved - TARGET_RAD) < 0.02, f"A: arm joint 15 q reached the target ({moved:.3f} vs {TARGET_RAD})"))
    else:
        print(out[-1500:])
    rc, out, s = run(a.iface, a.xr_dir, 2.0)
    print("-- B. lowstate stops after 2 s")
    r.append(check(rc == 1 and "[state-watchdog]" in out, f"B: controller force-exited with code 1 and the watchdog message (exit {rc})"))
    r.append(check("CTRL_DONE" not in out, "B: controller did not run to the end"))
    m = re.search(r"CHILD_PID (\d+)", out)
    time.sleep(0.5)
    alive = bool(m) and subprocess.run(["kill", "-0", m.group(1)], capture_output=True).returncode == 0
    r.append(check(bool(m) and not alive, "B: the controller's child process was killed too"))
    if alive:
        subprocess.run(["kill", "-9", m.group(1)])
    print(f"\n{sum(r)}/{len(r)} passed")
    return 0 if all(r) else 1


if __name__ == "__main__":
    sys.exit(main())
