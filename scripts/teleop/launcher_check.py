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
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18013            # not the default 8013, so a running launcher is not disturbed
START_WAIT_S = 20
PAGES = ("/", "/arm", "/ai", "/mode", "/grip")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def get(path, headers=None, follow=True):
    """(status, body) or, with follow=False, (status, body, response headers) so a redirect can be inspected."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    handlers = [urllib.request.HTTPSHandler(context=ctx)] + ([] if follow else [NoRedirect()])
    req = urllib.request.Request(f"https://127.0.0.1:{PORT}{path}", headers=headers or {})
    try:
        r = urllib.request.build_opener(*handlers).open(req, timeout=15)
    except urllib.error.HTTPError as e:   # a redirect when follow=False
        r = e
    body = r.read().decode("utf-8", "replace")
    return (r.status, body) if follow else (r.status, body, r.headers)


def has_ja(text):
    return any("\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff" for c in text)


def check_language(check):
    """English by default; Japanese by cookie or Accept-Language; /lang sets the cookie and goes back."""
    check(not has_ja(get("/mode")[1].split("</header>")[0].replace("日本語", "")), "language: English by default (header)")
    ja = get("/mode", {"Cookie": "g1tc_lang=ja"})[1]
    check("ダンピング" in ja, "language: cookie g1tc_lang=ja gives a Japanese page")
    check("ダンピング" in get("/mode", {"Accept-Language": "ja,en;q=0.5"})[1], "language: Accept-Language ja gives a Japanese page")
    check("ダンピング" not in get("/mode", {"Cookie": "g1tc_lang=en", "Accept-Language": "ja"})[1], "language: the cookie wins over Accept-Language")
    status, _, h = get("/lang?l=ja", follow=False)
    check(status in (302, 303) and "g1tc_lang=ja" in h.get("Set-Cookie", "") and h.get("Location") == "/", "language: /lang?l=ja sets the cookie and redirects")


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
            check_language(check)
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
