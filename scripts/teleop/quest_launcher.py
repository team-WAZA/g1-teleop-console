#!/usr/bin/env python3
"""Reception server: from the Quest browser, view G1 state, run gripper checks, and start/stop teleop (g1tc_teleop.py).
A lightweight HTTPS server meant to stay running.

Page layout: a header with the current state (G1 posture, FSM, stock motion controller, motors, teleop, gripper check result), then
  (1) G1 state and mode (motor table, mode switching), (2) gripper check / init, (3) teleop (arm + gripper + walking).

  <g1tc python> scripts/teleop/quest_launcher.py [--port 8013]

Open https://<this PC's IP>:8013 on the Quest to see the state and the start / stop buttons.
Once started, a link to the main page https://<IP>:8012/?ws=wss://<IP>:8012 appears (hand selection and pass-through are there).

- The main process runs as a single child process. A start request is refused if it is already running. Stop sends the main
  process's IPC (CMD_STOP) to BRAKE, then waits; if it does not stop in 10 s, SIGTERM (the main process still BRAKEs and cleans up on SIGTERM).
- The main process output goes to ~/g1-teleop-console/logs/quest_gripper_<time>.out; the page shows the last few lines.
- The certificate is the same one televuer uses (~/g1-teleop-console/xr_teleoperate/teleop/televuer/{cert,key}.pem). Accept the warning once on the Quest.
- To keep it running, make it a systemd user service (README.md). Do not use sudo.
- Arm + gripper: after the confirmation page, launch_on_damping.py is started.
  When damping (the safety person's remote operation) is detected, teleop starts and both arms move slowly to the zero pose. Arm tracking
  is started from the main page (arm the start, then left X for 1 s in pass-through view). Stop uses the teleop IPC (CMD_STOP; arms return to the initial pose, then exit).
  See README.md for the procedure.
- Release / restore of ai (G1's stock whole-body controller): calls mode_check.py --release / --restore in the same directory. Releasing
  makes the whole body limp, so a confirmation page comes first. Release may get no reply, so it is tried up to 2 times.
  The state is checked with --print (controller name / debug). The arm + gripper launcher refuses while ai is running, so release it first.
  Restore only while arm + gripper is stopped (whether restore works correctly is unverified).
"""
import argparse
import html
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import time
import uuid
from urllib.parse import urlparse

from aiohttp import web

from i18n import LANGS, get_lang, pick_lang, set_lang, t, tf, translate_html

HOME = os.path.expanduser("~")
# Locations differ per environment. Default is ~/g1-teleop-console; override with G1TC_* environment variables.
# REPO is derived from this file's location (so g1_monitor.py etc. come from the same checkout wherever it is launched).
REPO = os.environ.get("G1TC_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = os.environ.get("G1TC_PY") or sys.executable
MAIN = os.path.join(REPO, "scripts", "teleop", "quest_gripper.py")
XR_DIR = os.environ.get("G1TC_XR_DIR") or os.path.join(HOME, "g1-teleop-console", "xr_teleoperate")
CERT_DIR = os.environ.get("G1TC_CERT_DIR") or os.path.join(XR_DIR, "teleop", "televuer")
LOG_DIR = os.environ.get("G1TC_LOG_DIR") or os.path.join(HOME, "g1-teleop-console", "logs")
IPC_PREFIX = "@" if sys.platform == "linux" else "/tmp/"   # "@" = Linux abstract socket; macOS has none, so use a file in /tmp
DATA_ENDPOINT = f"ipc://{IPC_PREFIX}g1tc_gripper_data.ipc"
LAUNCH = os.path.join(REPO, "scripts", "teleop", "launch_on_damping.py")
TELEOP_DATA = f"ipc://{IPC_PREFIX}xr_teleoperate_data.ipc"
TELEOP_LOG = os.path.join(LOG_DIR, "teleop.log")
MODE_CHECK = os.path.join(REPO, "scripts", "teleop", "mode_check.py")
MONITOR = os.path.join(REPO, "scripts", "teleop", "g1_monitor.py")
G1_MODE = os.path.join(REPO, "scripts", "teleop", "g1_mode.py")
GRIP_CHECK = os.path.join(REPO, "scripts", "teleop", "gripper_check.py")
MONITOR_JSON = "/tmp/g1tc_g1_state.json"
# Modes switchable from the page (same as ALLOWED in g1_mode.py): (number, button label, description)
FSM_BUTTONS = [(1, "Damping mode", "Relaxes slowly and goes limp (emergency use; works even during teleop)"),
               (4, "Ready mode (stand up; remote L2+Up)", "Extends the legs and stands. Support with the harness so the feet just touch the floor"),
               (706, "Squat <-> Stand up", "Toggles between squatting and standing"),
               (501, "Regular mode (remote R1+X)", "Enters regular mode from standing in ready mode (this unit does not enter via 500)"),
               (3, "Sit", "Goes to a seated posture"),
               (702, "Get up from lying", "Gets up from a lying state"),
               (0, "Zero-torque mode", "The whole body goes completely limp. It falls without support")]
# Gripper inspect / test / calibrate (gripper_check.py)
GRIP_OPS = {"inspect": "Inspect (detect and read state; no motion)", "test": "Open/close test (close -> open -> close; ends closed)",
            "grasp": "Grasp test (grip an object, hold, then open)", "calibrate": "Calibrate (write zero point)"}
GRIP_SIDES = {"both": "Both hands", "right": "Right (CH1)", "left": "Left (CH2)"}
# Premises shown on each confirmation page (display only; nothing is ticked or checked by the server)
GRIP_TEST_CHECKS = {"clear": "No hands, objects, or cables between or around the gripper fingers",
                    "hold": "G1's arms are not moving (teleop is stopped). Only the gripper opens and closes"}
GRIP_GRASP_CHECKS = {"object": "An object to grip is ready (the gripper opens fully at start; put it between the fingers and support it during the 3 s wait)",
                     "hands": "Keep your own fingers out from between the fingers and their range of motion (hold the object by its edge)",
                     "hold": "G1's arms are not moving (teleop is stopped)"}
AI_CHECKS = {"support": "G1 is supported by a harness or stand (it will not fall when limp; with a harness, the straps are taut and bear its weight)",
             "clear": "No people or objects within reach of the arms and legs",
             "safety": "A safety person holds the remote and is in a position to cut power immediately"}
MOTION_CHECKS = {"stand": "G1 is standing under the stock motion controller (remote: ready state -> Regular mode R1+X). Arms do not move while damping. Keep the harness on for the first test",
                 "clear": "No people or objects within reach of the arms",
                 "safety": "A safety person holds the remote and is in a position to cut power immediately"}
WALK_CHECKS = {"stand": "G1 is standing under the stock motion controller (Regular mode)",
               "free": "The harness is removed (it would snag when walking). No people or objects within 2 m, and the floor is flat",
               "safety": "A safety person holds the remote and can stop immediately with damping (a software stop does not meet safety standards)"}
ARM_CHECKS = {"hang": "G1 is hanging from a harness (feet off the floor, or fixed in a seated posture)",
              "clear": "No people or objects within reach of the arms",
              "safety": "A safety person holds the remote and is in a position to cut power immediately"}
GRIP_CAL_CHECKS = {"closed": "Hold the gripper fully closed by hand and keep pressing (if not fully closed, the zero point and the open/close range will be off)",
                   "one": "Both hands are held fully closed (written one after the other; two people holding is safest)",
                   "after": "When done, let go and check the range with the open/close test"}
# Strength (gripper_check.py --strength; same as teleop "grip force"): push-in amount after contact, and approximate grip torque
GRIP_STRENGTH = {"weak": ("Weak", "0.1 rad, about 0.5 Nm"), "mid": ("Medium", "0.5 rad, about 2.5 Nm"), "strong": ("Strong", "1.0 rad, about 5 Nm")}
# Speed (gripper_check.py --speed; same as teleop "speed"). Actual speed is min(level, hand server limit kMaxDq). The default limit is 2.0 rad/s (dex1_server/README.md). The round-trip times below assume a build with the limit raised to 5.5
GRIP_SPEED = {"weak": ("Weak", "1.8 rad/s, about 5.7 s per round trip"), "mid": ("Medium", "3.6 rad/s (2.0 on a limit-2.0 build), about 2.9 s per round trip (5.2 s)"),
              "strong": ("Strong", "5.0 rad/s (2.0 on a limit-2.0 build), about 2.1 s per round trip (5.2 s)")}
TELEOP_KIND = {"motion": "Arm + gripper", "walk": "Arm + gripper + walking", "hang": "Arm + gripper (hanging)",
               "arm": "Arm only", "armwalk": "Arm + walking", "grip": "Gripper only"}
GRIP_ONLY_CHECKS = {"clear": "No hands, objects, or cables between or around the gripper fingers"}


def kind_of(arm: bool, grip: bool, walk: bool):
    """Key of TELEOP_KIND for the parts chosen on the page, or None if that combination does not exist.
    Walking runs on top of the arm teleop (--motion), so it needs the arms."""
    if walk and not arm:
        return None
    return {(True, True, False): "motion", (True, True, True): "walk", (True, False, False): "arm",
            (True, False, True): "armwalk", (False, True, False): "grip"}.get((arm, grip, walk))


def teleop_extra_args(arm: bool, grip: bool, walk: bool) -> list:
    """Arguments after -- for g1tc_teleop.py (through launch_on_damping.py)."""
    return (["--walk"] if walk else []) + ([] if grip else ["--hand", "none"])
MODES = {"dry": ["--dry-run"], "live": [], "fake": ["--fake-hand"]}
MODE_LABEL = {"dry": "dry-run (nothing sent to the hand)", "live": "live (the hand moves)", "fake": "fake hand"}

state = {"proc": None, "mode": None, "out": None, "started": None, "msg": "", "arm_proc": None, "arm_out": None, "iface": "eth0",
         "arm_motion": False, "arm_kind": None,
         "ai": "Not checked", "ai_time": None, "ai_log": [],
         "gc_proc": None, "gc_out": None, "gc_label": "", "gc_strength": "mid", "gc_speed": "weak"}


def mode_name(mon: dict) -> str:
    """Current G1 mode name: debug mode if the stock controller is stopped, otherwise the FSM name."""
    if mon.get("controller") == "debug":
        return "Debug mode"
    return mon.get("fsm_label") or "Loading"


def posture_name(post: str) -> str:
    """Rephrase the monitor's posture (judged from the stock leg kp/kd) so it does not overlap with mode names."""
    return {"Standing": "Upright", "Damping": "Limp", "Zero torque": "Limp"}.get(post, post)


def monitor_snapshot() -> dict:
    """State written by the monitor (g1_monitor.py). ok=False if stale (older than 3 s)."""
    try:
        with open(MONITOR_JSON) as f:
            d = json.load(f)
        if time.time() - float(d.get("t", 0)) > 3.0:
            d["ok"] = False
            d["error"] = "Monitor data is stale"
        return d
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"No monitor data ({type(e).__name__})", "motors": []}


REGULAR = -501          # The page's "To regular mode" (g1_mode.py --regular). A value that does not collide with FSM numbers


def set_mode(fsm: int) -> str:
    """Switch the G1 mode. Refused while teleop (arm + gripper) is running (damping is the exception)."""
    if fsm == REGULAR:
        if arm_running() or arm_launching():
            return "Teleop is running. Stop it in (3) first"
        try:
            r = subprocess.run([PY, G1_MODE, "--iface", state["iface"], "--regular"], capture_output=True, text=True, timeout=40)
            line = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith(("OK", "NG"))]
            return "To regular mode: " + (line[-1] if line else f"no response (code {r.returncode})")
        except subprocess.TimeoutExpired:
            return "To regular mode: did not finish in 40 s"
    label = next((b for n, b, _ in FSM_BUTTONS if n == fsm), None)
    if label is None:
        return f"Number {fsm} cannot be used for switching"
    if fsm != 1 and (arm_running() or arm_launching()):
        return "Teleop is running. Stop it in (3) before switching (only damping can be pressed now)"
    try:
        r = subprocess.run([PY, G1_MODE, "--iface", state["iface"], "--fsm", str(fsm)], capture_output=True, text=True, timeout=20)
        line = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith(("OK", "NG"))]
        return f"Mode switch ({label}): " + (line[-1] if line else f"no response (code {r.returncode})")
    except subprocess.TimeoutExpired:
        return f"Mode switch ({label}): did not finish in 20 s"


def grip_running() -> bool:
    return state["gc_proc"] is not None and state["gc_proc"].poll() is None


def grip_check(op: str, side: str) -> str:
    """Run gripper_check.py in the background. It uses the serial port, so refuse while teleop or the standalone gripper is running."""
    if op not in GRIP_OPS or side not in GRIP_SIDES:
        return "That combination cannot be used"
    if grip_running():
        return "A gripper inspection/test is running. Wait until it finishes"
    if running() or arm_running() or arm_launching():
        return "Teleop (3) or the standalone gripper is running. Stop it first (two hand servers cannot run at once)"
    os.makedirs(LOG_DIR, exist_ok=True)
    out = os.path.join(LOG_DIR, f"gripper_check_{op}_{side}_{time.strftime('%Y%m%d_%H%M%S')}.out")
    f = open(out, "wb")
    strength = state["gc_strength"]
    extra = ["--strength", strength, "--speed", state["gc_speed"]] if op in ("test", "grasp") else []
    state["gc_proc"] = subprocess.Popen([PY, GRIP_CHECK, op, "--side", side, "--iface", state["iface"], *extra], cwd=REPO,
                                        stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                        env=dict(os.environ, PYTHONUNBUFFERED="1"), start_new_session=True)
    state["gc_out"], state["gc_label"] = out, f"{GRIP_OPS[op]} / {GRIP_SIDES[side]}" + (f" / strength {GRIP_STRENGTH[strength][0]} / speed {GRIP_SPEED[state['gc_speed']][0]}" if extra else "")
    return f"Gripper: started {state['gc_label']} (result shows in (2))"


def mode_check(*flags, timeout=60):
    """Run mode_check.py and return (exit code, output lines)."""
    try:
        r = subprocess.run([PY, MODE_CHECK, "--iface", state["iface"], *flags], capture_output=True, text=True, timeout=timeout,
                           cwd=os.path.dirname(MODE_CHECK))
        lines = [l for l in (r.stdout + r.stderr).splitlines() if l.strip() and "multicast" not in l]
        return r.returncode, lines
    except subprocess.TimeoutExpired:
        return -1, [f"mode_check did not finish in {timeout} s"]


def ai_refresh() -> str:
    code, lines = mode_check("--print", timeout=30)
    name = lines[-1].strip() if lines else "unknown"
    state["ai"] = {"debug": "Stopped (debug mode)", "unknown": "Undetermined"}.get(name, f"Running ({name})")
    state["ai_time"] = time.strftime("%H:%M:%S")
    return state["ai"]


def ai_release() -> str:
    log = []
    ok = False
    for attempt in (1, 2):                      # There may be no reply (status=3104); try up to 2 times as in the procedure
        code, lines = mode_check("--release")
        log += [f"--- release attempt {attempt}"] + lines[-8:]
        if any("Released" in l or "Already in debug state" in l for l in lines):
            ok = True
            break
    state["ai_log"] = log
    now = ai_refresh()
    return ("Stopped the stock motion controller (debug mode; the whole body is limp)." if ok else "Could not stop it (try L2+R2 on the remote).") + f" Now: {now}"


def ai_restore() -> str:
    if arm_launching() or arm_running():
        return "Arm + gripper is running. Stop arm + gripper first, then restore"
    code, lines = mode_check("--restore")
    state["ai_log"] = ["--- restore"] + lines[-8:]
    ok = any("Restored" in l for l in lines)
    now = ai_refresh()
    return ("Restored the stock motion controller." if ok else "Could not restore it (power cycling is the sure way).") + f" Now: {now}"


def pgrep(pattern: str) -> list:
    """Python processes whose command line contains pattern (judged by executable). A shell whose command line merely contains the same string is not counted."""
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True).stdout.split()
    pids = []
    for p in out:
        if p == str(os.getpid()):
            continue
        try:
            # Judge by the executable: the process name (comm) can be something other than python, which would miss a running teleop
            if os.path.isdir("/proc"):
                exe = os.path.basename(os.path.realpath(f"/proc/{p}/exe"))
            else:                               # macOS: no /proc. A failed lookup must not hide a running teleop, so count it
                exe = subprocess.run(["ps", "-p", p, "-o", "comm="], capture_output=True, text=True).stdout.strip()
                exe = os.path.basename(exe) or "python"
            if exe.startswith("python") or exe.startswith("Python"):
                pids.append(p)
        except OSError:
            pass
    return pids


def arm_launching() -> bool:
    return state["arm_proc"] is not None and state["arm_proc"].poll() is None


def arm_running() -> bool:
    return bool(pgrep("scripts/teleop/g1tc_teleop.py"))


def teleop_ipc(cmd: str, timeout_s=3.0):
    import zmq
    ctx = zmq.Context.instance()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, int(timeout_s * 1000))
    req.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    req.connect(TELEOP_DATA)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": cmd})
        return req.recv_json()
    except Exception:  # noqa: BLE001
        return None
    finally:
        req.close()


def arm_start(motion=False, walk=False, grip=True) -> str:
    """Start arm + gripper. motion=False is hanging (debug mode, rt/lowcmd); True is standing (on top of the stock controller, rt/arm_sdk)."""
    if running():
        return "The standalone gripper main process is running. Stop it first (frees port 8012)"
    if grip_running():
        return "A gripper inspection/test (2) is running. Wait until it finishes"
    if arm_launching() or arm_running():
        return "Arm + gripper is already starting"
    if port_busy(8012):
        return "Port 8012 is used by another process. Stop it"
    ai_now = ai_refresh()
    if motion and "Running" not in ai_now:
        return f"Teleop can only be used while standing under the stock motion controller (now: {ai_now}). Stand it up with the remote first"
    if not motion:
        return "Hanging (debug mode) start is not offered here. Start it from a terminal with launch_on_damping.py"
    os.makedirs(LOG_DIR, exist_ok=True)
    out = os.path.join(LOG_DIR, f"launch_{time.strftime('%Y%m%d_%H%M%S')}.out")
    f = open(out, "wb")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    extra = teleop_extra_args(True, grip, walk)
    cmd = [PY, LAUNCH, "--iface", state["iface"], "--arm", "G1_29", "--xr-dir", XR_DIR, *(["--motion"] if motion else []),
           "--log", TELEOP_LOG, *(["--", *extra] if extra else [])]
    state["arm_motion"], state["arm_walk"], state["arm_kind"] = motion, walk, kind_of(True, grip, walk)
    state["arm_proc"] = subprocess.Popen(cmd, cwd=os.path.dirname(LAUNCH), stdin=subprocess.DEVNULL, stdout=f,
                                         stderr=subprocess.STDOUT, env=env, start_new_session=True)
    state["arm_out"] = out
    # The launcher exits within seconds if conditions are not met (e.g. standing but damping). Show that reason on the page as is
    for _ in range(40):
        if state["arm_proc"].poll() is not None:
            break
        if arm_running():
            break
        time.sleep(0.1)
    if state["arm_proc"].poll() not in (None, 0):
        why = [l for l in tail(out, 6) if "❌" in l]
        return "Not started: " + (why[-1].replace("[launch] ❌", "").strip() if why else f"launcher exited (code {state['arm_proc'].returncode})")
    if walk:
        return f"{TELEOP_KIND['walk' if grip else 'armwalk']}: started. Left stick moves forward/back/sideways, right stick turns"
    if motion:
        return f"{TELEOP_KIND['motion' if grip else 'arm']}: started. The stock motion controller keeps it standing; only the arms are taken over"
    return "Arm + gripper (hanging): launcher started. In debug mode teleop starts within seconds and both arms move slowly to the zero pose"


def arm_stop() -> str:
    msgs = []
    if arm_running():
        rep = teleop_ipc("CMD_STOP")
        msgs.append("Sent stop to teleop (arms return to the initial pose, then exit)" if rep else "Teleop IPC is not responding")
        t0 = time.time()
        while arm_running() and time.time() - t0 < 30:
            time.sleep(0.5)
        msgs.append("Exit confirmed" if not arm_running() else "Did not finish in 30 s. The safety person stops it with the remote or cuts power")
    if arm_launching():
        state["arm_proc"].send_signal(signal.SIGTERM)
        try:
            state["arm_proc"].wait(timeout=5)
        except subprocess.TimeoutExpired:
            state["arm_proc"].kill()
        msgs.append("Stopped the launcher waiting for damping")
    if running():
        msgs.append(stop())
    return " / ".join(msgs) or "Teleop is not running"


def running() -> bool:
    return state["proc"] is not None and state["proc"].poll() is None


def port_busy(port: int) -> bool:
    """True if something accepts TCP connections on this port (the services bind 0.0.0.0). Works on Linux and macOS."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.3)
        return sk.connect_ex(("127.0.0.1", port)) == 0


def tail(path, n=8):
    try:
        with open(path, "rb") as f:
            data = f.read()[-6000:].decode("utf-8", "replace").replace("\r", "\n")
        lines = [l for l in data.splitlines() if l.strip() and "SerialPort::recv" not in l]
        return lines[-n:]
    except OSError:
        return []


def ipc_stop(timeout_s=3.0) -> bool:
    import zmq
    ctx = zmq.Context.instance()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    req.setsockopt(zmq.SNDTIMEO, int(timeout_s * 1000))
    req.setsockopt(zmq.RCVTIMEO, int(timeout_s * 1000))
    req.connect(DATA_ENDPOINT)
    try:
        req.send_json({"reqid": str(uuid.uuid4()), "cmd": "CMD_STOP"})
        return req.recv_json().get("status") == "ok"
    except Exception:  # noqa: BLE001
        return False
    finally:
        req.close()


def start(mode: str) -> str:
    if grip_running():
        return "A gripper inspection/test (2) is running. Wait until it finishes"
    if running():
        return "The main process is already running. Stop it first"
    if arm_launching() or arm_running():
        return "Arm + gripper is running. Stop arm + gripper first"
    if port_busy(8012):
        return "Port 8012 is used by another process (e.g. a main process started from a terminal). Stop it"
    os.makedirs(LOG_DIR, exist_ok=True)
    out = os.path.join(LOG_DIR, f"quest_gripper_{time.strftime('%Y%m%d_%H%M%S')}.out")
    f = open(out, "wb")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    state["proc"] = subprocess.Popen([PY, MAIN, *MODES[mode]], cwd=REPO, stdin=subprocess.DEVNULL, stdout=f,
                                     stderr=subprocess.STDOUT, env=env, start_new_session=True)
    state.update(mode=mode, out=out, started=time.time())
    return f"Started ({MODE_LABEL[mode]})"


def stop() -> str:
    if not running():
        return "The main process is not running"
    ipc_stop()
    p = state["proc"]
    try:
        p.wait(timeout=10)
        return "Stopped (BRAKE applied)"
    except subprocess.TimeoutExpired:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=5)
            return "Stopped by SIGTERM"
        except subprocess.TimeoutExpired:
            p.kill()
            return "Force-killed (check BRAKE)"


CSS = """
/* G1 Teleop Console page design. Colors come only from :root variables. Dark surfaces and larger text for readability in the Quest browser */
:root{
  --bg:#0d1017;--surface:#151a23;--surface2:#1c2230;--surface3:#242b3b;--border:#2a3242;--border2:#38425a;
  --text:#e9edf5;--muted:#98a2b3;--faint:#6b7486;
  --accent:#4c8dff;--accent-ink:#fff;--ok:#22c55e;--ok-soft:#14321f;--warn:#f5a524;--warn-soft:#3a2a0c;
  --danger:#ef4444;--danger-soft:#3b1414;--info-soft:#13243d;
  --radius:14px;--radius-s:10px;--shadow:0 6px 24px rgba(0,0,0,.35)}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text);
  font-family:"Noto Sans JP","Hiragino Sans",system-ui,-apple-system,"Segoe UI",sans-serif;font-size:16px;line-height:1.5}
a{color:inherit;text-decoration:none}
/* Top bar */
.appbar{position:sticky;top:0;z-index:10;background:rgba(13,16,23,.92);backdrop-filter:blur(8px);border-bottom:1px solid var(--border)}
.appbar-row{display:flex;align-items:center;gap:12px;padding:12px 18px}
.brand{display:flex;align-items:baseline;gap:10px;margin-right:auto}
.brand b{font-size:22px;letter-spacing:.08em}
.brand span{color:var(--muted);font-size:14px}
.lang{display:flex;gap:4px}
.lang a{padding:6px 10px;border:1px solid var(--border);border-radius:8px;color:var(--muted);font-size:14px;font-weight:700}
.lang a.on{background:var(--accent);border-color:var(--accent);color:#fff}
.chips{display:flex;flex-wrap:wrap;gap:8px;padding:0 18px 12px}
.chip{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:999px;font-size:14px;font-weight:600;
  background:var(--surface2);border:1px solid var(--border);color:var(--muted)}
.chip::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--faint)}
.chip.ok{color:#bbf7d0;border-color:#1f5a35;background:var(--ok-soft)}.chip.ok::before{background:var(--ok)}
.chip.warn{color:#fde68a;border-color:#6a4b12;background:var(--warn-soft)}.chip.warn::before{background:var(--warn)}
.chip.hot{color:#fecaca;border-color:#7a2020;background:var(--danger-soft)}.chip.hot::before{background:var(--danger)}
.chip.off{color:var(--muted)}
/* Notice */
.toast{margin:14px 18px 0;padding:12px 16px;border-radius:var(--radius-s);background:var(--info-soft);border:1px solid #24426b;
  font-size:16px}
/* Layout */
.grid{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,1fr);gap:16px;padding:16px 18px 28px;align-items:start}
.col{display:flex;flex-direction:column;gap:16px;min-width:0}
@media (max-width:820px){.grid{grid-template-columns:1fr}}
/* Cards */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);box-shadow:var(--shadow);overflow:hidden}
.card.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent),var(--shadow)}
.card-h{display:flex;align-items:center;gap:12px;padding:14px 16px;border-bottom:1px solid var(--border);background:var(--surface2)}
.num{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;font-weight:800;font-size:15px;
  background:var(--accent);color:var(--accent-ink);flex:none}
.card-h h2{font-size:18px;margin:0;flex:1}
.card-b{padding:14px 16px 16px}
.label{display:block;font-size:12px;font-weight:700;letter-spacing:.08em;color:var(--faint);text-transform:uppercase;margin:16px 0 8px}
.label:first-child{margin-top:0}
.hint{font-size:14px;color:var(--muted);margin:8px 0 0}
.note{font-size:14px;padding:10px 12px;border-radius:var(--radius-s);margin:10px 0;background:var(--danger-soft);border:1px solid #7a2020;color:#fecaca}
/* Buttons */
button,.btn{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;min-height:52px;margin:0;padding:10px 16px;
  border-radius:var(--radius-s);border:1px solid var(--border2);background:var(--surface3);color:var(--text);
  font:inherit;font-size:17px;font-weight:600;text-align:center;cursor:pointer;white-space:normal;overflow-wrap:anywhere}
button small{display:block;font-weight:500;font-size:13px;color:inherit;opacity:.8}
button .stack{display:flex;flex-direction:column;align-items:center}
button:disabled{opacity:.35;cursor:not-allowed}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
button.go{background:var(--ok);border-color:var(--ok);color:#06210f}
button.caution{background:var(--warn);border-color:var(--warn);color:#2b1a00}
button.danger{background:var(--danger);border-color:var(--danger);color:#fff}
button.ghost{background:transparent}
.stack-btns{display:flex;flex-direction:column;gap:10px}
.parts{display:flex;flex-direction:column;gap:8px}.part{display:flex;gap:12px;align-items:center;font-size:18px;padding:6px 2px}
.part input{width:26px;height:26px;accent-color:var(--accent)}.part input:disabled+span{opacity:.4}
.card form,.card a{display:block;margin:0}
.open{display:inline-flex;align-items:center;gap:8px;min-height:46px;padding:10px 18px;border-radius:var(--radius-s);font-weight:700;font-size:16px}
.open.on{background:var(--accent);color:#fff}.open.disabled{background:var(--surface2);color:var(--faint);border:1px solid var(--border);pointer-events:none}
/* Selection (segmented) */
.seg{display:grid;grid-template-columns:repeat(var(--n,3),1fr);gap:6px;background:var(--bg);padding:6px;border-radius:12px;border:1px solid var(--border)}
.seg button{min-height:56px;background:transparent;border-color:transparent}
.seg button.sel{background:var(--accent);border-color:var(--accent);color:#fff}
/* Modes */
.modes{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.modes .wide{grid-column:1/-1}
.modes button{min-height:64px}
/* Motors */
.motors{display:grid;grid-template-columns:auto repeat(7,minmax(0,1fr));gap:6px;align-items:stretch}
.motors .rowh{font-size:13px;color:var(--muted);font-weight:700;align-self:center;padding-right:4px}
.m{background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:6px 6px;font-size:12px;line-height:1.3;min-width:0}
.m b{display:block;font-size:12px;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.m span{color:var(--muted)}
.m.warn{border-color:var(--warn);background:var(--warn-soft)}.m.bad{border-color:var(--danger);background:var(--danger-soft)}
.legs{grid-column:2/-1;font-size:13px;color:var(--muted);padding:6px 2px}
.kv{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
/* Log */
pre{margin:0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;white-space:pre-wrap;background:#0a0d13;
  border:1px solid var(--border);border-radius:var(--radius-s);padding:10px;max-height:10em;overflow:auto;color:#b8c2d3}
/* Confirmation page */
.confirm{max-width:760px;margin:0 auto;padding:24px 18px 40px}
.confirm h1{font-size:22px;margin:0 0 12px;color:#fde68a}
.confirm .warnbox{background:var(--warn-soft);border:1px solid #6a4b12;border-radius:var(--radius);padding:14px 16px;font-size:17px;margin-bottom:18px}
.premise{margin:14px 0;padding:0 0 0 22px;color:var(--muted,inherit)}.premise li{margin:6px 0}
.confirm .actions{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:20px}
"""

def page(request: web.Request) -> web.Response:
    host = request.host.split(":")[0]
    run = running()
    if state["proc"] is not None and not run and state["msg"].startswith("Started"):
        state["msg"] = f"The standalone gripper main process exited (code {state['proc'].returncode})"
    main_url = f"https://{host}:8012/?ws=wss://{host}:8012"
    serving = port_busy(8012)                          # If 8012 is up, the control page can be opened in any mode
    arm_run, arm_wait = arm_running(), arm_launching()
    E = html.escape

    def card(num, title, body, status="", active=False):
        return (f'<section class="card{" active" if active else ""}"><div class="card-h"><span class="num">{num}</span>'
                f'<h2>{E(title)}</h2>{status}</div><div class="card-b">{body}</div></section>')

    def chip(text, cls="off"):
        return f'<span class="chip {cls}">{E(text)}</span>'

    # --- State
    ai = str(state["ai"])
    ai_cls = "warn" if "Running" in ai else ("ok" if "Stopped" in ai else "off")
    kind = TELEOP_KIND[state["arm_kind"] or ("walk" if state.get("arm_walk") else ("motion" if state["arm_motion"] else "hang"))]
    if arm_run:
        now_txt, now_cls = f"Teleop running: {kind}", "hot"
    elif arm_wait:
        now_txt, now_cls = f"Teleop waiting to start: {kind}", "warn"
    elif run:
        now_txt, now_cls = "Gripper only running", "hot"
    else:
        now_txt, now_cls = "Teleop stopped", "off"
    open_btn = (f'<a class="open on" href="{main_url}">Open control page (8012) -&gt;</a>' if serving
                else '<a class="open disabled">Control page (8012): teleop is not running</a>')
    msg = f'<div class="toast">{E(state["msg"])}</div>' if state["msg"] else ""

    # --- (3) Teleop
    arm_log = "\n".join(E(l) for l in (tail(state["arm_out"], 5) if state["arm_out"] else []) + tail(TELEOP_LOG, 5))
    arm_state_txt = f"Running ({TELEOP_KIND['grip']})" if run and not arm_run else f"Running ({kind})" if arm_run else (f"Waiting to start ({kind})" if arm_wait else "Stopped")
    ai_on = "Running" in ai
    no_start = run or arm_run or arm_wait or grip_running()
    arm_body = f"""<div class="stack-btns">
<form class="parts" method="get" action="/arm"><span class="label">Parts to start</span>
<label class="part"><input type="checkbox" name="arm" value="1" checked><span>Arm</span></label>
<label class="part"><input type="checkbox" name="grip" value="1" checked><span>Gripper</span></label>
<label class="part"><input type="checkbox" name="walk" value="1"><span>Walking (needs the arm)</span></label>
<button class="go" {'disabled' if no_start else ''}><span class="stack">Start<small>To confirmation page</small></span></button></form>
<form method="post" action="/arm/stop"><button class="danger" {'' if (arm_run or arm_wait or run) else 'disabled'}>Stop (return arms, then exit)</button></form></div>
<p class="hint">In pass-through, the arms follow only while the middle finger is gripped, and the trigger opens/closes the gripper. Left stick moves forward/back/sideways, right stick turns (it does not walk unless a stick is touched). Can only be started while G1 is standing under the stock motion controller{'.' if ai_on else ' (the stock controller is not running now; stand it up with the remote).'}</p>
<span class="label">Log</span><pre>{arm_log}</pre>"""
    card_arm = card("3", "Teleop", arm_body, chip(arm_state_txt, "hot" if arm_run else ("warn" if arm_wait else "off")), arm_run or arm_wait)

    # --- (1) G1 state and mode
    mon = monitor_snapshot()
    if mon.get("ok"):
        post = mon.get("posture") or "-"
        bad = mon.get("bad") or []
        g1_status = chip(mode_name(mon), "ok" if post == "Standing" else "warn")
        top = (f'<div class="kv">{chip(posture_name(post), "ok" if post == "Standing" else "warn")}'
               f'{chip("Motors " + str(mon.get("enabled")) + "/29", "hot" if bad else "ok")}'
               f'<span class="hint" style="margin:0">State reports {mon.get("state_hz")}/s</span></div>')
        if bad:
            top += (f'<div class="note"><b>Down or faulty: {E(", ".join(bad))}</b><br>The SDK has no command to restart an individual motor. '
                    'Teleop keeps sending "enable" to all motors, so a motor stopped by protection recovers once the cause (e.g. temperature) clears. If it does not, '
                    'end teleop, press Damping below, then stand it up again with the remote. If the temperature is high, let it rest.</div>')

        def cell(m):
            tip = ", ".join(m["issues"]) or "OK"
            cls = {"bad": " bad", "warn": " warn", "ok": ""}[m["level"]]
            return (f'<div class="m{cls}" title="{E(tip)}"><b>{E(m["name"].replace("_", " "))}</b>'
                    f'<span>{"on" if m["mode"] == 1 else "off"} {m["temp"]} C<br>{m["tau"]:+.1f}Nm{" E" + hex(m["err"]) if m["err"] else ""}</span></div>')
        ms = mon.get("motors") or []
        arms = ms[15:29]
        motor_html = ""
        if len(arms) == 14:
            legs_bad = [m["name"] for m in ms[0:15] if m["level"] != "ok"]
            motor_html = ('<div class="motors"><span class="rowh">Left arm</span>' + "".join(cell(m) for m in arms[0:7])
                          + '<span class="rowh">Right arm</span>' + "".join(cell(m) for m in arms[7:14])
                          + '<span class="rowh">Legs/waist</span><span class="legs">'
                          + (E("Caution: " + ", ".join(legs_bad)) if legs_bad else "All 15 OK") + "</span></div>")
    else:
        g1_status = chip("Unavailable", "off")
        top = f'<div class="kv">{chip(mon.get("error", "Unavailable"), "off")}</div>'
        motor_html = ""
    mode_btns = ('<a class="wide" href="/mode?fsm=%d"><button class="primary"><span class="stack">To regular mode'
                 '<small>Ready mode -&gt; regular, automatically (to confirmation page)</small></span></button></a>' % REGULAR)
    for n, b, d in FSM_BUTTONS:
        if n == 1:
            mode_btns = (f'<form class="wide" method="post" action="/mode/set"><input type="hidden" name="fsm" value="1">'
                         f'<button class="danger"><span class="stack">{E(b)}<small>{E(d)}</small></span></button></form>') + mode_btns
        else:
            mode_btns += f'<a href="/mode?fsm={n}"><button><span class="stack">{E(b)}<small>To confirmation page</small></span></button></a>'
    g1_body = f"""{top}
<span class="label">Arm motors</span>{motor_html or '<p class="hint">No motor data</p>'}
<span class="label">Switch mode</span>
<div class="modes">{mode_btns}</div>
<p class="hint">While teleop (3) is running, only damping can be switched to. Damping can be pressed without confirmation (emergency use).</p>"""
    card_g1 = card("1", "G1 state and mode", g1_body, g1_status)

    # --- (2) Gripper inspect / test / calibrate
    gc_run = grip_running()
    gc_busy = gc_run or run or arm_run or arm_wait
    gc_lines = tail(state["gc_out"], 14) if state["gc_out"] else []
    gc_result = next((l for l in reversed(gc_lines) if l.startswith(("OK", "NG"))), "")
    if gc_run:
        gc_status = chip("Running: " + state["gc_label"], "warn")
    elif gc_result:
        gc_status = chip("OK" if gc_result.startswith("OK") else "NG", "ok" if gc_result.startswith("OK") else "hot")
    else:
        gc_status = chip("Not run", "off")
    dis = "disabled" if gc_busy else ""
    gc_log = "\n".join(E(l) for l in gc_lines)
    csv_name = next((os.path.basename(l.split("CSV:", 1)[1].strip()) for l in reversed(tail(state["gc_out"], 40) if state["gc_out"] else [])
                     if l.startswith("CSV:")), "")
    gc_csv = (f'<p class="hint">Log (torque, temperature, angle, etc., 100 Hz): <a style="color:#9cc2ff;text-decoration:underline" '
              f'href="/logs/{E(csv_name)}">{E(csv_name)}</a></p>' if csv_name else "")

    def seg(action, cur, items):
        return (f'<div class="seg" style="--n:{len(items)}">' + "".join(
            f'<form method="post" action="{action}"><input type="hidden" name="s" value="{k}">'
            f'<button class="{"sel" if k == cur else ""}" {dis}><span class="stack">{E(v[0])}<small>{E(v[1])}</small></span></button></form>'
            for k, v in items.items()) + "</div>")
    st_word, sp_word = GRIP_STRENGTH[state["gc_strength"]][0], GRIP_SPEED[state["gc_speed"]][0]
    gc_body = f"""{('<div class="toast" style="margin:0 0 10px">' + E(gc_result) + '</div>') if gc_result and not gc_run else ''}
<form method="post" action="/grip/run"><input type="hidden" name="op" value="inspect"><input type="hidden" name="side" value="both">
<button {dis}><span class="stack">Inspect: both hands<small>Restarts the hand server, detects, and reads angle, temperature, and MError. No motion</small></span></button></form>
<span class="label">Strength (same as teleop "grip force")</span>{seg("/grip/strength", state["gc_strength"], GRIP_STRENGTH)}
<span class="label">Speed (same as teleop "speed")</span>{seg("/grip/speed", state["gc_speed"], GRIP_SPEED)}
<span class="label">Tests</span>
<div class="stack-btns">
<a href="/grip?op=test&side=both"><button class="go" {dis}><span class="stack">Open/close test: both hands<small>Strength {st_word} / speed {sp_word} (to confirmation page)</small></span></button></a>
<a href="/grip?op=grasp&side=both"><button class="go" {dis}><span class="stack">Grasp test: both hands<small>Strength {st_word} / speed {sp_word} (to confirmation page)</small></span></button></a>
<a href="/grip?op=calibrate&side=both"><button class="caution" {dis}><span class="stack">Calibrate: both hands<small>Close by hand and write the zero point (to confirmation page)</small></span></button></a>
</div>{gc_csv}
<p class="hint">{'Unavailable while teleop (3) is running (two hand servers cannot run at once).' if (run or arm_run or arm_wait) else
 'If it does not move: inspect -&gt; (if there is an MError, power-cycle the 24 V) -&gt; open/close test. Calibrate only if the fully-closed position is off.'}</p>
<span class="label">Output</span><pre>{gc_log}</pre>"""
    card_gc = card("2", "Gripper inspection / init", gc_body, gc_status, gc_run)

    # --- Top bar state
    if mon.get("ok"):
        post = mon.get("posture") or "-"
        bad = mon.get("bad") or []
        head = (chip("G1: " + posture_name(post), "ok" if post == "Standing" else "warn") + chip(mode_name(mon), "off")
                + chip("Stock motion controller: " + ai, ai_cls)
                + (chip("Motor fault: " + ", ".join(bad), "hot") if bad else chip(f"Motors {mon.get('enabled')}/29 OK", "ok")))
    else:
        head = chip("G1: " + mon.get("error", "Unavailable"), "off")
    head += chip(now_txt, now_cls)
    if gc_run:
        head += chip("Gripper: " + state["gc_label"] + " running", "warn")
    elif gc_result:
        head += chip("Gripper: " + ("OK" if gc_result.startswith("OK") else "NG"), "ok" if gc_result.startswith("OK") else "hot")
    body = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>G1 Teleop Console</title><style>{CSS}</style></head><body>
<header class="appbar"><div class="appbar-row"><div class="brand"><b>G1TC</b><span>Teleop launcher</span></div>{lang_switch()}{open_btn}</div>
<div class="chips">{head}</div></header>
{msg}
<main class="grid"><div class="col">{card_g1}</div><div class="col">{card_gc}{card_arm}</div></main>
<script>
// Swap only the contents every 3 s (no page reload, so the scroll position is kept)
setInterval(async () => {{
  try {{
    const r = await fetch("/", {{cache: "no-store"}});
    if (!r.ok) return;
    const doc = new DOMParser().parseFromString(await r.text(), "text/html");
    const y = window.scrollY;
    const keep = Object.fromEntries([...document.querySelectorAll(".parts input")].map(i => [i.name, i.checked]));
    for (const i of doc.querySelectorAll(".parts input")) if (i.name in keep) i.checked = keep[i.name];
    document.body.replaceChildren(...doc.body.childNodes);
    window.scrollTo(0, y);
  }} catch (e) {{}}
}}, 3000);
// Walking runs on top of the arm teleop: without the arm it cannot be chosen
function syncParts() {{
  const f = document.querySelector(".parts"); if (!f) return;
  const arm = f.elements.arm, walk = f.elements.walk;
  walk.disabled = !arm.checked; if (!arm.checked) walk.checked = false;
}}
document.addEventListener("change", syncParts);
new MutationObserver(syncParts).observe(document.body, {{childList: true}});
syncParts();
</script>
</body></html>"""
    return web.Response(text=translate_html(body), content_type="text/html")

async def h_index(request):
    return page(request)


async def h_start(request):
    data = await request.post()
    mode = data.get("mode", "live")           # Only live can be chosen from the page (dry-run and fake hand: run quest_gripper.py directly from a terminal)
    state["msg"] = start(mode if mode in MODES else "live")
    raise web.HTTPFound("/")


async def h_stop(request):
    state["msg"] = stop()
    raise web.HTTPFound("/")


async def h_arm(request):
    """Confirmation page before start for the parts chosen on the page (?arm=1&grip=1&walk=1)."""
    q = request.query
    arm, grip, walk = "arm" in q, "grip" in q, "walk" in q
    key = kind_of(arm, grip, walk)
    if key is None:
        state["msg"] = "Choose the arm and/or gripper (walking needs the arm)"
        raise web.HTTPFound("/")
    title = f"Confirm before starting teleop \"{TELEOP_KIND[key]}\""
    hand = " In pass-through, the arms follow only while the middle finger is gripped, and the trigger opens/closes the gripper."
    if key == "grip":
        warn = "Starts the control page (8012) for the grippers only. The arms and legs are not touched. The trigger opens/closes the gripper."
        return confirm_page(title, t(warn), "/arm/start", {"grip": 1}, GRIP_ONLY_CHECKS, "Confirmed. Start", danger=True)
    if walk:
        warn = ("The stock motion controller keeps G1 standing while teleop takes over the arms, and <b>G1 walks: left stick for forward/back/sideways (up to 0.3 m/s), "
                "right stick for turning (up to 0.3 rad/s)</b>. The harness is removed, so there is a risk of falling. Releasing the sticks stops it. If Quest data is interrupted for 0.3 s, it pauses and stops walking. "
                "To stop reliably, the safety person puts it into damping with the remote.")
    else:
        warn = ("The stock motion controller keeps handling the legs and balance while teleop takes over only the arms (rt/arm_sdk). G1 stays standing, "
                "and the remote still works. rt/arm_sdk works while standing but <b>not while damping</b>, so stand it up before starting. "
                "Moving the arms fast can make the body sway from the reaction.")
    hidden = {"arm": 1, **({"grip": 1} if grip else {}), **({"walk": 1} if walk else {})}
    checks = WALK_CHECKS if walk else MOTION_CHECKS
    return confirm_page(title, t(warn) + (t(hand) if grip else ""), "/arm/start", hidden, checks, "Confirmed. Start", danger=True)


async def h_ai(request):
    """Confirmation page for releasing / restoring ai."""
    op = request.query.get("op", "release")
    if op == "restore":
        title, warn, action, label = ("Confirm before restoring the stock motion controller",
                                      "Restores Unitree's stock motion controller (internal name ai). The posture may change at the moment it returns. Whether this restores correctly is unverified.",
                                      "/ai/restore", "Confirmed. Restore the stock motion controller")
    else:
        title, warn, action, label = ("Confirm before stopping the stock motion controller",
                                      "Stops Unitree's stock motion controller (internal name ai) and enters debug mode. <b>Balance control stops and the whole body goes limp.</b>",
                                      "/ai/release", "Confirmed. Stop it (to debug mode)")
    return confirm_page(title, t(warn), action, {}, AI_CHECKS, label, danger=op != "restore")


async def _in_thread(fn, *a):
    import asyncio
    return await asyncio.get_running_loop().run_in_executor(None, fn, *a)


async def h_mode(request):
    """Confirmation page for mode switching (other than damping). Will not switch unless all 3 items are checked."""
    try:
        fsm = int(request.query.get("fsm", "-1"))
    except ValueError:
        fsm = -1
    item = next(((n, b, d) for n, b, d in FSM_BUTTONS if n == fsm), None)
    if fsm == REGULAR:
        item = (REGULAR, "Regular mode", "Sends ready mode (stand up, FSM 4) then regular mode (FSM 501) in order (same as remote L2+Up -> R1+X). "
                "From zero torque, damping is inserted first. The legs move a lot while standing up. If it does not stand, it stops partway")
    if item is None:
        raise web.HTTPFound("/")
    return confirm_page(f"Confirm before switching to \"{item[1]}\"", html.escape(t(item[2])) + t(". G1's whole-body behavior will change."),
                        "/mode/set", {"fsm": fsm}, AI_CHECKS, "Confirmed. Switch")


def confirm_page(title, warn, action, hidden: dict, checks: dict, label, extra="", danger=False) -> web.Response:
    """Confirmation page. warn is inserted as raw HTML."""
    items = "<ul class=\'premise\'>" + "".join(f"<li>{html.escape(v)}</li>" for v in checks.values()) + "</ul>"
    hid = "".join(f'<input type="hidden" name="{k}" value="{html.escape(str(v))}">' for k, v in hidden.items())
    body = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>G1TC {html.escape(title)}</title><style>{CSS}</style></head><body>
<header class="appbar"><div class="appbar-row"><div class="brand"><b>G1TC</b><span>Confirm</span></div>{lang_switch()}</div></header>
<div class="confirm"><h1>{html.escape(title)}</h1><div class="warnbox">{warn}</div>
<form method="post" action="{action}">{hid}{extra}{items}
<div class="actions"><a class="btn ghost" href="/">Back</a>
<button class="{'danger' if danger else 'primary'}">{html.escape(label)}</button></div></form></div></body></html>"""
    return web.Response(text=translate_html(body), content_type="text/html")

async def h_grip(request):
    op, side = request.query.get("op", ""), request.query.get("side", "")
    if op not in ("test", "calibrate", "grasp") or side not in GRIP_SIDES:
        raise web.HTTPFound("/")
    speed_name, speed_detail = GRIP_SPEED[state["gc_speed"]]
    strength_name, push = GRIP_STRENGTH[state["gc_strength"]]
    if op == "grasp":
        title = f"Confirm before gripper grasp test ({GRIP_SIDES[side]})"
        warn = tf("Restarts the hand server, then the gripper <b>opens fully -> waits 3 s (put an object between the fingers and support it) -> closes at {speed}</b>. "
                  "After contact, it squeezes only up to {push} from the contact angle (strength {strength}). "
                  "<b>It holds for 5 s and then opens</b>, so take the object then. "
                  "If the temperature reaches 70 C or an MError appears, it opens immediately and aborts. Torque, temperature, angle, etc. are all saved to a CSV, with a link in (2). About 15 s in total.",
                  speed=t(speed_detail.split(", ")[0]), push=t(push), strength=t(strength_name))
        return confirm_page(title, warn, "/grip/run", {"op": op, "side": side}, GRIP_GRASP_CHECKS, "Confirmed. Start")
    if op == "test":
        title = f"Confirm before gripper open/close test ({GRIP_SIDES[side]})"
        warn = tf("Restarts the hand server, then moves the gripper <b>fully closed -> fully open -> fully closed</b> at {speed_detail} (speed {speed}), ending closed. "
                  "Strength is {strength} (command up to {push} beyond the measured angle). Weak is slower (about 1 rad/s; about 25 s in total). "
                  "Nothing is sent to the arms. The hand server is stopped when it finishes.",
                  speed_detail=t(speed_detail), speed=t(speed_name), strength=t(strength_name), push=t(push))
        checks = GRIP_TEST_CHECKS
    else:
        title = f"Confirm before gripper calibration ({GRIP_SIDES[side]})"
        warn = t("Does the same as the stock hand server's calibration (-c). <b>It writes the current angle to the motor as the zero point</b>. "
                "Press the grippers of <b>both hands</b> fully closed by hand (written right then left, one after the other). Writing takes a few seconds. When done, let go and check the range with the open/close test.")
        checks = GRIP_CAL_CHECKS
    return confirm_page(title, warn, "/grip/run", {"op": op, "side": side}, checks, "Confirmed. Start")


LANG_COOKIE = "g1tc_lang"


def lang_switch() -> str:
    cur = get_lang()
    return '<div class="lang">' + "".join(
        f'<a href="/lang?l={code}"{" class=on" if code == cur else ""}>{label}</a>' for code, label in (("en", "EN"), ("ja", "日本語"))) + "</div>"


@web.middleware
async def lang_middleware(request, handler):
    set_lang(pick_lang(request.cookies.get(LANG_COOKIE), request.headers.get("Accept-Language")))
    return await handler(request)


async def h_lang(request):
    """Remember the language in a cookie and go back to the page that asked (same host only)."""
    lang = request.query.get("l", "")
    ref = urlparse(request.headers.get("Referer", ""))
    back = (ref.path + ("?" + ref.query if ref.query else "")) if ref.netloc == request.host and ref.path != "/lang" else "/"
    resp = web.HTTPFound(back)
    if lang in LANGS:
        resp.set_cookie(LANG_COOKIE, lang, max_age=365 * 24 * 3600, path="/", secure=True, samesite="Lax")
    raise resp


async def h_log(request):
    """Serve the CSV of a grasp / open-close test (only gripper_*.csv in ~/g1-teleop-console/logs)."""
    name = request.match_info["name"]
    if "/" in name or not (name.startswith("gripper_") and name.endswith(".csv")):
        raise web.HTTPNotFound()
    path = os.path.join(LOG_DIR, name)
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{name}"'})


async def h_grip_strength(request):
    data = await request.post()
    if data.get("s") in GRIP_STRENGTH and not grip_running():
        state["gc_strength"] = data["s"]
        state["msg"] = f"Gripper test strength: {GRIP_STRENGTH[data['s']][0]} ({GRIP_STRENGTH[data['s']][1]})"
    raise web.HTTPFound("/")


async def h_grip_speed(request):
    data = await request.post()
    if data.get("s") in GRIP_SPEED and not grip_running():
        state["gc_speed"] = data["s"]
        state["msg"] = f"Gripper test speed: {GRIP_SPEED[data['s']][0]} ({GRIP_SPEED[data['s']][1]})"
    raise web.HTTPFound("/")


async def h_grip_run(request):
    data = await request.post()
    state["msg"] = grip_check(data.get("op", ""), data.get("side", ""))
    raise web.HTTPFound("/")


async def h_mode_set(request):
    data = await request.post()
    try:
        fsm = int(data.get("fsm", "-1"))
    except ValueError:
        fsm = -1
    state["msg"] = await _in_thread(set_mode, fsm)
    raise web.HTTPFound("/")


async def h_ai_release(request):
    data = await request.post()
    state["msg"] = await _in_thread(ai_release)
    raise web.HTTPFound("/")


async def h_ai_restore(request):
    data = await request.post()
    state["msg"] = await _in_thread(ai_restore)
    raise web.HTTPFound("/")


async def h_ai_status(request):
    state["msg"] = "Stock motion controller: " + await _in_thread(ai_refresh)
    raise web.HTTPFound("/")


async def h_arm_start(request):
    data = await request.post()
    arm, grip, walk = "arm" in data, "grip" in data, "walk" in data
    if kind_of(arm, grip, walk) is None:
        state["msg"] = "Choose the arm and/or gripper (walking needs the arm)"
    elif not arm:
        state["msg"] = await _in_thread(start, "live")
    else:
        state["msg"] = await _in_thread(arm_start, True, walk, grip)
    raise web.HTTPFound("/")


async def h_arm_stop(request):
    state["msg"] = arm_stop()
    raise web.HTTPFound("/")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8013)
    ap.add_argument("--iface", default="eth0", help="Wired interface to G1 (used to start arm + gripper)")
    args = ap.parse_args()
    state["iface"] = args.iface
    print(f"[quest_launcher] repo={REPO} py={PY} xr_dir={XR_DIR} cert_dir={CERT_DIR} log_dir={LOG_DIR} iface={args.iface}", flush=True)

    import threading

    def _monitor_keeper():                     # Keep the monitor (g1_monitor.py, read-only) resident and restart it if it dies
        while not state.get("quitting"):
            p = subprocess.Popen([PY, MONITOR, "--iface", args.iface, "--out", MONITOR_JSON], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            state["monitor_proc"] = p
            p.wait()
            time.sleep(3)
    threading.Thread(target=_monitor_keeper, daemon=True).start()

    def _ai_watch():                           # Update the stock controller state from the monitor data every 2 s
        while True:
            mon = monitor_snapshot()
            c = mon.get("controller")
            if c:
                state["ai"] = "Stopped (debug mode)" if c == "debug" else f"Running ({c})"
                state["ai_time"] = time.strftime("%H:%M:%S")
            time.sleep(2)
    threading.Thread(target=_ai_watch, daemon=True).start()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(os.path.join(CERT_DIR, "cert.pem"), os.path.join(CERT_DIR, "key.pem"))
    app = web.Application(middlewares=[lang_middleware])
    app.add_routes([web.get("/", h_index), web.post("/start", h_start), web.post("/stop", h_stop),
                    web.get("/arm", h_arm), web.post("/arm/start", h_arm_start), web.post("/arm/stop", h_arm_stop),
                    web.get("/ai", h_ai), web.post("/ai/release", h_ai_release), web.post("/ai/restore", h_ai_restore),
                    web.post("/ai/status", h_ai_status), web.get("/mode", h_mode), web.post("/mode/set", h_mode_set),
                    web.get("/lang", h_lang), web.get("/grip", h_grip), web.post("/grip/run", h_grip_run), web.post("/grip/strength", h_grip_strength), web.post("/grip/speed", h_grip_speed), web.get("/logs/{name}", h_log)])

    def _stop_monitor():                       # The monitor runs in its own session (start_new_session), so it outlives this server. Always stop it
        state["quitting"] = True               # Stop the restart loop first
        mp = state.get("monitor_proc")
        if mp is not None and mp.poll() is None:
            mp.terminate()

    def _term(signum, frame):
        if running():
            stop()
        _stop_monitor()
        sys.exit(0)
    signal.signal(signal.SIGTERM, _term)
    try:                                       # aiohttp run_app handles SIGTERM itself and exits, so cleanup is also in finally
        web.run_app(app, host="0.0.0.0", port=args.port, ssl_context=ctx, print=lambda *a: print(*a, flush=True))
    finally:
        if running():
            stop()
        _stop_monitor()
    return 0


if __name__ == "__main__":
    sys.exit(main())
