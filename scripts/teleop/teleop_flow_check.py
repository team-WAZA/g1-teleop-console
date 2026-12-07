#!/usr/bin/env python3
"""Run the whole arm teleop (g1tc_teleop.py) against mock_robot.py, then drive it with teleop_cmd.py. No robot, no Quest, no hand.

  1. g1tc_teleop.py starts, releases the (fake) motion controller, builds the IK and reaches "Press [r] to start".
  2. teleop_cmd.py status reports READY; teleop_cmd.py start is accepted.
  3. The fake robot keeps receiving rt/lowcmd while tracking is on.
  4. teleop_cmd.py stop makes the process return the arms and exit by itself, leaving no child process.
Exits 0 only if all pass. It does not show the Quest page or the camera; the real Quest input is not exercised.

    <g1tc python> scripts/teleop/teleop_flow_check.py --iface lo --xr-dir ~/g1-teleop-console/xr_teleoperate   # macOS: --iface lo0
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
READY_WAIT_S = 90
STOP_WAIT_S = 60
TRACK_S = 3.0
MOCK_S = 150


def cmd(args, stdin=None, timeout=60):
    r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "teleop_cmd.py"), *args], input=stdin, capture_output=True,
                       text=True, timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", required=True)
    ap.add_argument("--xr-dir", required=True)
    a = ap.parse_args()
    results = []

    def check(cond, label):
        print(("PASS " if cond else "FAIL ") + label)
        results.append(cond)

    mock = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_robot.py"), "--iface", a.iface, "--duration", str(MOCK_S)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(2)
    log_path = os.path.join(tempfile.mkdtemp(prefix="g1tc_flow_"), "teleop.log")
    log = open(log_path, "w")
    tele = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "g1tc_teleop.py"), "--network-interface", a.iface, "--hand", "none",
                             "--no-cam", "--no-hud", "--xr-dir", a.xr_dir], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        ready = False
        for _ in range(READY_WAIT_S * 2):
            if tele.poll() is not None:
                break
            if "Press [r] to start" in open(log_path, errors="replace").read():
                ready = True
                break
            time.sleep(0.5)
        check(ready, "teleop reached 'Press [r] to start' (fake motion controller released, IK and arm controller up)")
        if ready:
            rc, out = cmd(["status", "--iface", a.iface])
            check("'READY': True" in out, "teleop_cmd status: READY")
            rc, out = cmd(["start", "--iface", a.iface], stdin="yes\n")
            check("CMD_START accepted" in out, "teleop_cmd start: accepted")
            time.sleep(TRACK_S)
            check(tele.poll() is None, "teleop is still running while tracking")
            rc, out = cmd(["stop", "--iface", a.iface], timeout=STOP_WAIT_S + 30)
            deadline = time.time() + STOP_WAIT_S
            while tele.poll() is None and time.time() < deadline:
                time.sleep(0.5)
            check(tele.poll() == 0, f"teleop_cmd stop: the process returned the arms and exited by itself with code 0 (exit {tele.poll()})")
    finally:
        if tele.poll() is None:
            try:
                os.killpg(tele.pid, 9)
            except ProcessLookupError:
                pass
        mock.terminate()
        try:
            mout = mock.communicate(timeout=20)[0]
        except subprocess.TimeoutExpired:
            mock.kill()
            mout = mock.communicate()[0]
    s = next((json.loads(l.split(" ", 1)[1]) for l in mout.splitlines() if l.startswith("MOCK_SUMMARY ")), None)
    check(bool(s) and s["lowcmd_msgs"] > 0, "fake robot received rt/lowcmd" + (f" ({s['lowcmd_msgs']} msgs, {s['rate_hz']} Hz, bad CRC {s['bad_crc']})" if s else " (no summary from the mock)"))
    text = open(log_path, errors="replace").read()
    check("Traceback" not in text, "no Traceback in the teleop log")
    if "Traceback" in text:
        print(text[text.index("Traceback"):][:1500])
    print(f"\n{sum(results)}/{len(results)} passed   (teleop log: {os.path.abspath(log_path)})")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
