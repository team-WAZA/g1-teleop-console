#!/usr/bin/env python3
"""Start quest_launcher.py against mock_robot.py (no robot) and fetch its pages over HTTPS. Exits 0 only if all pass.

Read-only: it only GETs pages. It never presses a start/stop button.

    <g1tc python> scripts/teleop/launcher_check.py --iface lo --xr-dir ~/g1-teleop-console/xr_teleoperate   # macOS: --iface lo0
"""
import argparse
import os
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18013            # not the default 8013, so a running launcher is not disturbed
START_WAIT_S = 20
PAGES = ("/", "/arm", "/ai", "/mode", "/grip")


def get(path):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(f"https://127.0.0.1:{PORT}{path}", context=ctx, timeout=15) as r:
        return r.status, r.read().decode("utf-8", "replace")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", required=True)
    ap.add_argument("--xr-dir", required=True)
    a = ap.parse_args()
    env = dict(os.environ, G1TC_PY=sys.executable, G1TC_XR_DIR=a.xr_dir, G1TC_LOG_DIR=tempfile.mkdtemp(prefix="g1tc_launcher_"))
    mock = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_robot.py"), "--iface", a.iface, "--duration", "60"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    launcher = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "quest_launcher.py"), "--iface", a.iface, "--port", str(PORT)],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    results = []

    def check(cond, label):
        print(("PASS " if cond else "FAIL ") + label)
        results.append(cond)

    try:
        body = None
        for _ in range(START_WAIT_S * 2):
            if launcher.poll() is not None:
                break
            try:
                status, body = get("/")
                break
            except Exception:
                time.sleep(0.5)
        check(launcher.poll() is None and body is not None, "launcher is up and answers HTTPS")
        if body is not None:
            for path in PAGES:
                try:
                    status, text = get(path)
                    check(status == 200 and len(text) > 200, f"GET {path} -> {status} ({len(text)} bytes)")
                except Exception as e:  # noqa: BLE001
                    check(False, f"GET {path}: {e}")
    finally:
        try:
            os.killpg(launcher.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            out = launcher.communicate(timeout=15)[0]
        except subprocess.TimeoutExpired:
            os.killpg(launcher.pid, signal.SIGKILL)
            out = launcher.communicate()[0]
        mock.kill()
    bad = [l for l in out.splitlines() if "Traceback" in l or "Error" in l]
    check(not bad, "no Traceback/Error in the launcher output" + (f" (first: {bad[0][:100]})" if bad else ""))
    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
