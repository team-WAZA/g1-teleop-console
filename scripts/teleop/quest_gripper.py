#!/usr/bin/env python3
"""Open and close Dex1-1 with the Quest controller triggers only. Nothing is sent to the arms.

  <g1tc python> scripts/teleop/quest_gripper.py [--hand none|both|right|left] [--network-interface lo] [--dry-run] [--fake-hand]

Prerequisites (README.md):
  - This script starts and stops the modified hand server
    (~/g1-teleop-console/dex1/dex1_port_mapped/bin/dex1_1_gripper_server) as a child process.
    The hand selection can be changed from the Quest page buttons (Both / Right / Left / Stop server),
    the terminal keys (1 / 2 / 3 / 0), or IPC (quest_gripper_cmd.py hand both|right|left|none).
    Right = /dev/rcom_ch1, left = /dev/rcom_ch2.
  - On the Quest, open https://<this PC's IP>:8012/?ws=wss://<this PC's IP>:8012 in the browser (nothing arrives without ?ws=).
    Buttons and status are shown at the top of the page. Entering pass-through shows an HUD (status and controls) at the upper right of the view.
  - Run it in the dedicated Python environment (G1TC_PY; it uses televuer and unitree_sdk2py under ~/g1-teleop-console).

State: SAFE (hold the current angle, ignore the trigger) <-> ARMED (follow the trigger) -> STOP (BRAKE and exit)
  There are four ways to switch, all driving the same state machine.
    In Quest VR : each press of the A button (A on the right controller; X on the left if only the left hand is used) toggles SAFE <-> ARMED. Hold B (Y) for 1 s to STOP
    Quest page  : ARMED / SAFE / Exit buttons
    Terminal    : a = ARMED, d = SAFE, q = STOP (confirm with Enter)
    IPC         : quest_gripper_cmd.py status|arm|disarm|stop (ZMQ, ipc://@g1tc_gripper_*.ipc; same format as xr_teleoperate --ipc)
  Starts in SAFE. --start-armed starts in ARMED.
  The trigger direction (pull = close <-> pull = open) is switched with the page buttons, the terminal key r, or IPC invert.
  --trigger-opens starts with it reversed. The page also shows a link to the launcher (8013). When changing hands, always return to SAFE and BRAKE before swapping servers.

Mapping: release the trigger (index finger) = open (--open-rad, default 5.2), pull fully = close (--closed-rad, default 0.05).
  The televuer wrapper (TeleData) returns the trigger value as "10.0 = released, 0.0 = fully pulled" (same direction as the hand pinch distance).
  It is normalized here to 0-1 (1 = fully pulled) and then mapped to an angle. Hand pinch (--input-mode hand) maps a distance of 7 cm -> 5 cm to 0-1.
  The angle range is [0.05, 5.2] rad, same as dds_gripper_ramp (after calibration: closed about -0.06, fully open about 5.35).

Safety:
  - The command never leads the measured angle by more than --max-step rad per cycle (same idea as upstream DELTA_GRIPPER_CMD;
    if the hand stalls on a grasped object the command does not run ahead, and the force saturates around kp 5 x 0.1 rad).
  - If the state topic stops for --stale-s seconds, send zero gains (BRAKE) and wait. STOP also sends BRAKE for 0.5 s.
  - If no tracking data arrives for --xr-stale-s seconds or more (controller out of view, Quest disconnected), hold the current angle.
  - At startup, check that 8012 and the IPC endpoint are free and exit immediately if a previous session is left over. SIGTERM also runs BRAKE and child-process cleanup.
  - --dry-run does not publish to DDS. --fake-hand runs everything with a fake hand without starting the hand server (for checking Quest, page and IPC).
    --selftest checks only the mapping and the step limit, without XR or DDS.

HUD (on by default, --no-hud to disable): at the upper right of the pass-through view, always shows the state (SAFE/ARMED, trigger, current angle, hand selection) and the controls.
  Text is drawn on the PC into a transparent PNG with PIL and shown with Vuer's ImageBackground. HUDPlane (becomes a white plate without a material and the stream stops) and
  Text3D (waits for an external font and MotionControllers stops) are not used.
  Enter pass-through with the page's "Pass-through" button (immersive-ar). "Virtual Reality" (immersive-vr) is opaque.
"""
import argparse
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time
from multiprocessing import Array, Value

OPEN_DEFAULT, CLOSED_DEFAULT = 5.2, 0.05   # rad. Q_MAX / Q_MIN of dds_gripper_ramp.cpp
KP, KD = 5.0, 0.05                          # same as the official test_gripper
BRAKE_S = 0.5
IPC_PREFIX = "@" if sys.platform == "linux" else "/tmp/"   # "@" = Linux abstract socket; macOS has none, so use a file in /tmp
DATA_ENDPOINT = f"ipc://{IPC_PREFIX}g1tc_gripper_data.ipc"   # name that does not collide with xr_teleoperate's @xr_teleoperate_data.ipc
HB_ENDPOINT = f"ipc://{IPC_PREFIX}g1tc_gripper_hb.ipc"
HUD_W, HUD_H = 600, 302                      # HUD image (RGBA). Smaller means a lighter PNG to send. Fits 1 status line + 6 guide lines. Width 600 so the longest guide line (576 px) is not clipped
CAM_FPS = 15.0                               # frames/s of the G1 camera shown in pass-through. videohub delivers at most about 15 new images/s (fetching in parallel does not help)
HUD_REF_H = 170                              # --hud-height refers to an image of this height (taller images keep the same text size)
HUD_FONTS = ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
             "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", "/System/Library/Fonts/Hiragino Sans W4.ttc")
HUD_GUIDE = ("A: toggle SAFE / ARMED      Hold B 1 s: stop", "Trigger: pull = close   release = open")
HUD_GUIDE_INVERT = ("A: toggle SAFE / ARMED      Hold B 1 s: stop", "Trigger: pull = open   release = close")
B_HOLD_S = 1.0
DEBOUNCE_S = 0.3
PAGE_STATUS_LEN = 1024   # status line and selection JSON (a multibyte note can overflow a small buffer)

SAFE, ARMED, STOP = "SAFE", "ARMED", "STOP"
HAND_PORTS = {"right": "/dev/rcom_ch1", "left": "/dev/rcom_ch2"}       # fixed names created by a udev rule on the PC, not included here (CH1 = right, CH2 = left)
HAND_CHOICES = ("none", "both", "right", "left")
HAND_SIDES = {"none": [], "both": ["right", "left"], "right": ["right"], "left": ["left"]}
HAND_LABEL = {"none": "None", "both": "Both", "right": "Right", "left": "Left"}
SERVER_BIN_DEFAULT = "~/g1-teleop-console/dex1/dex1_port_mapped/bin/dex1_1_gripper_server"
SERVER_DETECT_S = 12.0

# Page button -> request (number passed from the Vuer child process to the parent via shared memory)
REQ_NONE = 0
HAND_REQ = {"hand_both": 1, "hand_right": 2, "hand_left": 3, "hand_none": 4}
HAND_REQ_NAME = {1: "both", 2: "right", 3: "left", 4: "none"}
MODE_REQ = {"mode_arm": 1, "mode_safe": 2, "mode_stop": 3, "trig_invert": 4, "trig_close": 5, "trig_open": 6,
            "arm_reserve": 7, "arm_cancel": 8, "arm_rehome": 9, "grip_weak": 10, "grip_mid": 11, "grip_strong": 12,
            "speed_weak": 13, "speed_mid": 14, "speed_strong": 15}
# Joint lock: 40 + hand (left 0 / right 7) + joint (0 shoulder pitch ... 6 wrist yaw). 54 = release all
for _si, _side in enumerate(("left", "right")):
    for _j in range(7):
        MODE_REQ[f"lock_{_side}_{_j}"] = 40 + _si * 7 + _j
MODE_REQ["lock_clear"] = 54
ARM_JOINT_SHORT = ("ShP", "ShR", "ShY", "Elb", "WrR", "WrP", "WrY")
# Per-hand grip force and speed: 20 + hand (right 0 / left 6) + kind (force 0 / speed 3) + level (weak 0 / mid 1 / strong 2)
for _si, _side in enumerate(("right", "left")):
    for _ki, _kind in enumerate(("grip", "speed")):
        for _li, _lv in enumerate(("weak", "mid", "strong")):
            MODE_REQ[f"{_kind}_{_side}_{_lv}"] = 20 + _si * 6 + _ki * 3 + _li
MODE_REQ_CMD = {1: "CMD_ARM", 2: "CMD_DISARM", 3: "CMD_STOP", 4: "CMD_INVERT", 5: "CMD_TRIG_CLOSE", 6: "CMD_TRIG_OPEN"}


# ---------------------------------------------------------------- mapping (pure functions, covered by selftest)
CTRL_RELEASED, CTRL_PRESSED = 10.0, 0.0   # TeleData triggerValue (10.0 - raw * 10)
PINCH_OPEN, PINCH_CLOSED = 7.0, 5.0       # TeleData pinchValue (thumb-index distance in cm). Same as upstream Dex1 control


def normalize_input(value: float, mode: str) -> float:
    """Normalize a TeleData value to 0-1 (1 = fully closed). controller: 10 -> 0, hand: 7 cm -> 5 cm. Clamped at the ends."""
    a, b = (CTRL_RELEASED, CTRL_PRESSED) if mode == "controller" else (PINCH_OPEN, PINCH_CLOSED)
    t = (a - float(value)) / (a - b)
    return min(1.0, max(0.0, t))


def trigger_to_target(t: float, open_rad: float, closed_rad: float) -> float:
    """Map a normalized 0-1 value to an angle. 0 = open, 1 = closed."""
    return open_rad + (closed_rad - open_rad) * min(1.0, max(0.0, float(t)))


def step_toward(measured: float, target: float, max_step: float) -> float:
    """Return a command toward target that is at most max_step away from the measured angle per cycle."""
    return min(max(target, measured - max_step), measured + max_step)


def ports_spec(selection: str) -> str:
    """DEX1_PORTS for the hand server (<right>,<left>; '-' = unused)."""
    sides = HAND_SIDES[selection]
    return ",".join(HAND_PORTS[s] if s in sides else "-" for s in ("right", "left"))


class Toggle:
    """Toggle on a button rising edge (with debounce). Also detects long presses."""

    def __init__(self, debounce_s: float = DEBOUNCE_S):
        self.debounce_s = debounce_s
        self.prev = False
        self.last_edge = -1e9
        self.press_start = None

    def rising(self, pressed: bool, now: float) -> bool:
        edge = pressed and not self.prev and (now - self.last_edge) > self.debounce_s
        if pressed and not self.prev:
            self.press_start = now
        if not pressed:
            self.press_start = None
        self.prev = pressed
        if edge:
            self.last_edge = now
        return edge

    def held_for(self, now: float) -> float:
        return 0.0 if self.press_start is None else now - self.press_start


def selftest() -> int:
    assert abs(normalize_input(10.0, "controller") - 0.0) < 1e-9 and abs(normalize_input(0.0, "controller") - 1.0) < 1e-9
    assert abs(normalize_input(5.0, "controller") - 0.5) < 1e-9 and normalize_input(12.0, "controller") == 0.0
    assert abs(normalize_input(7.0, "hand") - 0.0) < 1e-9 and abs(normalize_input(5.0, "hand") - 1.0) < 1e-9 and normalize_input(15.0, "hand") == 0.0
    assert abs(trigger_to_target(0.0, 5.2, 0.05) - 5.2) < 1e-9
    assert abs(trigger_to_target(1.0, 5.2, 0.05) - 0.05) < 1e-9
    assert abs(trigger_to_target(0.5, 5.2, 0.05) - 2.625) < 1e-9
    assert abs(trigger_to_target(normalize_input(10.0, "controller"), 5.2, 0.05) - 5.2) < 1e-9   # release = open
    assert abs(step_toward(1.0, 5.0, 0.1) - 1.1) < 1e-9 and abs(step_toward(1.0, 0.0, 0.1) - 0.9) < 1e-9
    assert abs(step_toward(1.0, 1.05, 0.1) - 1.05) < 1e-9
    tg = Toggle(0.3)
    assert tg.rising(True, 0.0) and not tg.rising(True, 0.1) and not tg.rising(False, 0.2)
    assert not tg.rising(True, 0.25) and tg.rising(True, 1.0) is False
    assert tg.rising(False, 1.1) is False and tg.rising(True, 1.2) is True
    assert abs(tg.held_for(2.4) - 1.2) < 1e-9
    assert ports_spec("both") == "/dev/rcom_ch1,/dev/rcom_ch2" and ports_spec("right") == "/dev/rcom_ch1,-"
    assert ports_spec("left") == "-,/dev/rcom_ch2" and ports_spec("none") == "-,-"
    print("selftest OK: trigger 0 -> 5.2 rad(open), 1 -> 0.05 rad(closed), step limited, toggle debounced, ports spec")
    return 0


# ---------------------------------------------------------------- hand connection
class GripperLink:
    """Publish to rt/dex1/<side>/cmd and subscribe to rt/dex1/<side>/state. No publishing when dry_run."""

    def __init__(self, side: str, dry_run: bool):
        from unitree_sdk2py.core.channel import ChannelPublisher, ChannelSubscriber
        from unitree_sdk2py.idl.default import unitree_go_msg_dds__MotorCmd_
        from unitree_sdk2py.idl.unitree_go.msg.dds_ import MotorCmds_, MotorStates_

        self.side, self.dry_run = side, dry_run
        self.q, self.q_time = None, 0.0
        self.lock = threading.Lock()
        self.msg = MotorCmds_()
        self.msg.cmds = [unitree_go_msg_dds__MotorCmd_()]
        self.pub = ChannelPublisher(f"rt/dex1/{side}/cmd", MotorCmds_)
        self.pub.Init()
        self.sub = ChannelSubscriber(f"rt/dex1/{side}/state", MotorStates_)
        self.sub.Init(self._on_state, 10)

    def _on_state(self, msg):
        with self.lock:
            self.q, self.q_time = float(msg.states[0].q), time.monotonic()

    def state(self):
        with self.lock:
            return self.q, self.q_time

    def send(self, q: float, kp: float = KP, kd: float = KD):
        c = self.msg.cmds[0]
        c.mode, c.q, c.dq, c.tau, c.kp, c.kd = 1, float(q), 0.0, 0.0, float(kp), float(kd)
        if not self.dry_run:
            self.pub.Write(self.msg)

    def brake(self, seconds: float = BRAKE_S):
        q, _ = self.state()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.send(q if q is not None else 0.0, 0.0, 0.0)
            time.sleep(0.005)


class FakeGripper:
    """For checks without the hand server. A fake hand that follows the command at 3 rad/s. No DDS."""

    def __init__(self, side: str, q0: float = 2.0):
        self.side, self.q, self.q_time, self.last = side, q0, time.monotonic(), time.monotonic()

    def state(self):
        return self.q, time.monotonic()

    def send(self, q: float, kp: float = KP, kd: float = KD):
        now = time.monotonic()
        if kp > 0:
            self.q = step_toward(self.q, q, 3.0 * (now - self.last))
        self.last = now

    def brake(self, seconds: float = BRAKE_S):
        time.sleep(min(seconds, 0.1))


class HandServer:
    """Start and stop the modified hand server (dex1_port_mapped) as a child process and read the detected hands."""

    def __init__(self, binary: str, network: str):
        self.binary = os.path.expanduser(binary)
        self.network = network
        self.proc = None
        self.selection = "none"
        self.detected = {}          # side -> port
        self.error = ""
        self.lines = []
        self.log_path = None

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _reader(self, proc, lines):
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            if "SerialPort::recv" in line or "does not reply" in line:
                continue
            lines.append(line)

    def start(self, selection: str) -> bool:
        """Start the server for the selected hand and wait up to SERVER_DETECT_S seconds for detection. Detected hands go into self.detected."""
        self.stop()
        self.selection, self.detected, self.error, self.lines = selection, {}, "", []
        if selection == "none":
            return True
        if not os.path.exists(self.binary):
            self.error = f"server binary not found: {self.binary}"
            return False
        env = dict(os.environ, DEX1_PORTS=ports_spec(selection))
        self.log_path = os.path.expanduser(f"~/g1-teleop-console/logs/hand_server_{time.strftime('%Y%m%d_%H%M%S')}.log")
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        self.proc = subprocess.Popen([self.binary, "-n", self.network], cwd=os.path.dirname(self.binary), env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self._reader, args=(self.proc, self.lines), daemon=True).start()
        t0 = time.monotonic()
        want = set(HAND_SIDES[selection])
        while time.monotonic() - t0 < SERVER_DETECT_S:
            for line in list(self.lines):
                if "Side:" in line and "Port:" in line:
                    side = line.split("Side:")[1].split()[0]
                    port = line.split("Port:")[1].split()[0]
                    self.detected[side] = port
                if "Motors not found" in line:
                    self.error = "Motors not found (check power, cables and the CH mapping)"
            if set(self.detected) == want or self.error or not self.running():
                break
            time.sleep(0.2)
        with open(self.log_path, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        if not self.running() and not self.error:
            self.error = f"server exited (code {self.proc.returncode})"
        missing = want - set(self.detected)
        if missing and not self.error:
            self.error = f"not detected: {sorted(missing)}"
        return not self.error

    def stop(self):
        if self.running():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def status(self) -> str:
        if self.selection == "none":
            return "Hand server: stopped"
        det = ", ".join(f"{s}={os.path.basename(p)}" for s, p in sorted(self.detected.items())) or "none detected"
        run = "running" if self.running() else "stopped"
        return f"Hand server: {HAND_LABEL[self.selection]} ({run}, {det})" + (f" Error: {self.error}" if self.error else "")


# ---------------------------------------------------------------- IPC (switching from a terminal or other processes)
class IpcServer:
    """Receive commands on REP and publish state at 10 Hz on PUB. Same format as xr_teleoperate/utils/ipc.py."""

    CMDS = ("CMD_ARM", "CMD_DISARM", "CMD_STOP", "CMD_INVERT", "CMD_TRIG_CLOSE", "CMD_TRIG_OPEN", "CMD_HAND_BOTH", "CMD_HAND_RIGHT", "CMD_HAND_LEFT", "CMD_HAND_NONE")

    def __init__(self, on_cmd, get_state):
        import zmq
        self.zmq, self.on_cmd, self.get_state = zmq, on_cmd, get_state
        self.ctx = zmq.Context.instance()
        self.rep = self.ctx.socket(zmq.REP)
        self.rep.setsockopt(zmq.LINGER, 0)
        self.rep.bind(DATA_ENDPOINT)
        self.pub = self.ctx.socket(zmq.PUB)
        self.pub.setsockopt(zmq.LINGER, 0)
        self.pub.bind(HB_ENDPOINT)
        self.running = True
        threading.Thread(target=self._rep_loop, daemon=True).start()
        threading.Thread(target=self._hb_loop, daemon=True).start()

    def _rep_loop(self):
        poller = self.zmq.Poller()
        poller.register(self.rep, self.zmq.POLLIN)
        while self.running:
            if not poller.poll(100):
                continue
            try:
                req = self.rep.recv_json()
            except Exception as e:  # noqa: BLE001
                self.rep.send_json({"repid": 1, "status": "error", "msg": str(e)})
                continue
            reqid, cmd = req.get("reqid"), req.get("cmd")
            if reqid is None:
                self.rep.send_json({"repid": 0, "status": "error", "msg": "reqid not provided"})
            elif cmd not in self.CMDS:
                self.rep.send_json({"repid": reqid, "status": "error", "msg": f"cmd not supported: {cmd}"})
            else:
                self.on_cmd(cmd)
                self.rep.send_json({"repid": reqid, "status": "ok", "msg": "ok"})

    def _hb_loop(self):
        while self.running:
            try:
                self.pub.send_json(self.get_state())
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.1)

    def close(self):
        self.running = False
        time.sleep(0.15)
        self.rep.close()
        self.pub.close()


# ---------------------------------------------------------------- Quest side (HUD and page buttons)
class Hud:
    """Draw the state and controls into a transparent PNG (RGBA numpy) and put it in shared memory. The TeleVuer child process shows it."""

    def __init__(self):
        import numpy as np
        from PIL import ImageFont

        self.np = np
        self.buf = Array("B", HUD_W * HUD_H * 4, lock=True)
        self.ver = Value("i", 0, lock=True)
        self.font = self.font_small = None
        self.font_path, self.fonts = None, {}
        for p in HUD_FONTS:
            if os.path.exists(p):
                self.font, self.font_small = ImageFont.truetype(p, 30), ImageFont.truetype(p, 24)
                self.font_path = p
                break
        if self.font is None:
            self.font = self.font_small = ImageFont.load_default()   # ASCII only
        self.last_text = None

    def update(self, status: str, armed: bool, guide=HUD_GUIDE):
        """Redraw only when the text changes (reduces PNG sends)."""
        text = (status, armed, tuple(guide))
        if text == self.last_text:
            return
        self.last_text = text
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (HUD_W, HUD_H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        used = min(HUD_H, 62 + 40 * len(guide) + 8)          # paint the background only down to the used rows (the rest is transparent)
        d.rounded_rectangle((0, 0, HUD_W - 1, used - 1), radius=14, fill=(0, 0, 0, 150))
        d.text((16, 10), status, font=self._fit(d, status, self.font, 30), fill=(255, 90, 90, 255) if armed else (90, 255, 140, 255))
        for i, line in enumerate(guide):
            d.text((16, 62 + 40 * i), line, font=self._fit(d, line, self.font_small, 24), fill=(255, 255, 255, 255))
        arr = self.np.asarray(img, dtype=self.np.uint8).reshape(-1)
        with self.buf.get_lock():
            self.np.frombuffer(self.buf.get_obj(), dtype=self.np.uint8)[:] = arr
        with self.ver.get_lock():
            self.ver.value += 1


    def _fit(self, d, text, font, size):
        """Shrink a line that does not fit the width (minus 16 px margins on each side) until it fits."""
        if self.font_path is None or d.textlength(text, font=font) <= HUD_W - 32:
            return font
        from PIL import ImageFont
        for sz in range(size - 1, 13, -1):
            if sz not in self.fonts:
                self.fonts[sz] = ImageFont.truetype(self.font_path, sz)
            if d.textlength(text, font=self.fonts[sz]) <= HUD_W - 32:
                return self.fonts[sz]
        return self.fonts[14]


class CamFeed:
    """Fetch the G1 head camera (stock video service videohub, unitree_sdk2py VideoClient.GetImageSample) in the parent process
    and put the downscaled RGB in shared memory. The Vuer child process shows it in pass-through via ImageBackground. Nothing is installed on PC2.
    1920x1080 JPEG, about 0.06 s per frame, up to about 15 new frames/s (one still image per request, not a video stream).
    Decoded at 1/2, shrunk to 640x360, CAM_FPS frames/s. Not fetched while show is 0."""

    W, H = 640, 360

    def __init__(self, source="videohub", label="G1 camera", host="192.168.123.164", size=None):
        """source: "videohub" (stock G1 head camera), "teleimager:<camera name>" (teleimager image server on PC2),
        "v4l:<device>" (a camera on the operator PC via USB, read directly with OpenCV; e.g. a wrist RealSense D405).
        size=(W, H) changes the size."""
        if size:
            self.W, self.H = size
        self.source, self.label, self.host = source, label, host
        self.buf = Array("B", self.W * self.H * 3, lock=True)
        self.ver = Value("i", 0, lock=True)
        self.show = Value("i", 0, lock=True)          # hidden at first
        self.sent = Value("i", 0, lock=True)          # frames sent to pass-through (counted by the child process; for diagnostics)
        self.err = Array("c", 160, lock=True)
        self.running = False

    def set_err(self, text: str):
        b = text.encode("utf-8")[:159]
        with self.err.get_lock():
            self.err[:] = b + b"\0" * (160 - len(b))

    def get_err(self) -> str:
        with self.err.get_lock():
            return bytes(self.err[:]).split(b"\0", 1)[0].decode("utf-8", "replace")

    def start(self, ready=lambda: True):
        """Start fetching once ready() is true (after DDS initialization)."""
        self.running = True
        threading.Thread(target=self._run, args=(ready,), daemon=True).start()

    def _run(self, ready):
        import cv2
        import numpy as np
        while self.running and not ready():
            time.sleep(0.2)
        client = None
        last_frame = None
        while self.running:
            t0 = time.monotonic()
            if not self.show.value:
                time.sleep(0.3)
                continue
            try:
                if self.source.startswith("v4l:"):
                    # Camera attached directly to the operator PC. A separate thread reads; here we use the latest frame (read blocks at 30 fps)
                    if client is None:
                        client = _V4LReader(self.source.split(":", 1)[1])
                    img, t_img = client.latest()
                    if client.error:
                        self.set_err(f"{self.label}: {client.error}")
                    if img is None or t_img == getattr(self, "_t_img", None):
                        time.sleep(0.02)
                        continue
                    self._t_img = t_img
                elif self.source == "videohub":
                    if client is None:
                        from unitree_sdk2py.go2.video.video_client import VideoClient
                        client = VideoClient()
                        client.SetTimeout(1.0)
                        client.Init()
                    code, data = client.GetImageSample()
                    if code != 0 or not data:
                        self.set_err(f"{self.label}: no image received (response {code})")
                        time.sleep(1.0)
                        continue
                    img = cv2.imdecode(np.frombuffer(bytes(data), np.uint8), cv2.IMREAD_REDUCED_COLOR_2)   # decode at 960x540 (fast)
                else:
                    # teleimager image server on PC2 (ZMQ). Ask 192.168.123.164:60000 for the config; fall back to the local config if unreachable
                    name = self.source.split(":", 1)[1]
                    if client is None:
                        from teleimager.image_client import ImageClient
                        client = ImageClient(host=self.host, request_bgr=True)
                        cfg = client.get_cam_config().get(name, {})
                        if not cfg.get("enable_zmq"):
                            self.set_err(f"{self.label}: ZMQ is disabled for {name} on the PC2 image server")
                    frame = getattr(client, f"get_{name.replace('_camera', '')}_frame")()
                    img = frame.bgr if frame else None
                    if img is None or img is last_frame:
                        if time.monotonic() - getattr(self, "_got_t", 0.0) > 2.0:
                            self.set_err(f"{self.label}: nothing arrives from the PC2 ({self.host}) image server")
                        time.sleep(0.03)
                        continue
                    last_frame = img
                    self._got_t = time.monotonic()
                if img is None:
                    self.set_err(f"{self.label}: cannot read the image")
                    time.sleep(1.0)
                    continue
                small = cv2.cvtColor(cv2.resize(img, (self.W, self.H), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
                with self.buf.get_lock():
                    np.frombuffer(self.buf.get_obj(), dtype=np.uint8)[:] = small.reshape(-1)
                with self.ver.get_lock():
                    self.ver.value += 1
                self.set_err("")
            except Exception as e:  # noqa: BLE001
                self.set_err(f"{self.label}: {type(e).__name__}: {e}")
                client = None
                time.sleep(2.0)
            time.sleep(max(0.0, 1.0 / CAM_FPS - (time.monotonic() - t0)))


class _V4LReader:
    """Keep reading a V4L2 camera with OpenCV and hold the latest frame. Reopen every 2 s if it disappears.
    On exit, atexit closes the camera before stopping the thread (otherwise OpenCV's thread can dump core with "FATAL: exception not rethrown")."""

    _all = []

    def __init__(self, dev: str, w: int = 640, h: int = 480, fps: int = 30):
        self.dev, self.w, self.h, self.fps = dev, w, h, fps
        self.img, self.t, self.error = None, 0.0, ""
        self.lock = threading.Lock()
        self.running = True
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()
        if not _V4LReader._all:
            import atexit
            atexit.register(_V4LReader.stop_all)
        _V4LReader._all.append(self)

    @classmethod
    def stop_all(cls):
        for r in cls._all:
            r.running = False
        for r in cls._all:
            r.th.join(timeout=1.0)

    def _run(self):
        import cv2
        while self.running:
            cap = cv2.VideoCapture(self.dev, cv2.CAP_V4L2)
            if not cap.isOpened():
                self.error = f"cannot open ({os.path.basename(self.dev)}; check the USB connection)"
                time.sleep(2.0)
                continue
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.w)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.h)
            cap.set(cv2.CAP_PROP_FPS, self.fps)
            fails = 0
            while fails < 30 and self.running:
                ok, img = cap.read()
                if not ok or img is None:
                    fails += 1
                    time.sleep(0.03)
                    continue
                fails = 0
                with self.lock:
                    self.img, self.t = img, time.monotonic()
                self.error = ""
            cap.release()
            if not self.running:
                return
            self.error = "read failed (unplugged?); reopening"
            time.sleep(2.0)

    def latest(self):
        with self.lock:
            return self.img, self.t


def find_realsense_color() -> dict:
    """Return the color-image device of each RealSense D405 on the operator PC, keyed by serial number ({serial: /dev/v4l/by-id/...}).
    One D405 exposes 6 /dev/video nodes; color (YUYV 640x480 30 fps) is video-index4."""
    import glob
    out = {}
    for p in sorted(glob.glob("/dev/v4l/by-id/*RealSense*Depth_Camera_405*-video-index4")):
        serial = p.split("_")[-1].split("-video-index")[0]
        out[serial] = p
    return out


class PageBridge:
    """Bridge between the page buttons (received in the Vuer child process) and the parent process. Requests are numbers; state is a string plus a selection (JSON)."""

    def __init__(self):
        self.hand_req = Value("i", REQ_NONE, lock=True)
        self.mode_req = Value("i", REQ_NONE, lock=True)
        self.status = Array("c", PAGE_STATUS_LEN, lock=True)
        self.sel = Array("c", PAGE_STATUS_LEN, lock=True)
        self.ver = Value("i", 0, lock=True)
        self.alive = Value("d", 0.0, lock=True)       # time.time() when the parent control loop last ran. If it stalled, the child stops directly
        self.last = None

    @staticmethod
    def _put(arr, text: str):
        b = text.encode("utf-8")[:PAGE_STATUS_LEN - 1]
        with arr.get_lock():
            arr[:] = b + b"\0" * (PAGE_STATUS_LEN - len(b))

    @staticmethod
    def _get(arr) -> str:
        with arr.get_lock():
            return bytes(arr[:]).split(b"\0", 1)[0].decode("utf-8", "replace")

    def set_status(self, text: str, sel: dict = None):
        """Pass the status line (text) and the current selection (sel: hand / grip / inv / arm / note). Redraws only on change."""
        import json
        key = (text, json.dumps(sel or {}, sort_keys=True, ensure_ascii=False))
        if key == self.last:
            return
        self.last = key
        self._put(self.status, text)
        self._put(self.sel, key[1])
        with self.ver.get_lock():
            self.ver.value += 1

    def get_status(self) -> str:
        return self._get(self.status)

    def get_sel(self) -> dict:
        import json
        try:
            return json.loads(self._get(self.sel) or "{}")
        except ValueError:
            return {}

    def take(self, value) -> int:
        with value.get_lock():
            v, value.value = value.value, REQ_NONE
        return v


PAGE_LABELS = {"title": "G1 Gripper", "row2": "Control:", "mode_arm": "ARMED (start following)", "mode_safe": "SAFE (hold)",
               "mode_stop": "Exit"}
# Selection look: green = selected (safe side), red = active state, gray = not selected
GRIP_WORD = {"weak": "Weak", "mid": "Mid", "strong": "Strong"}
# Colors of the control page (8012). Same values as :root in the launcher (8013) CSS
PANEL_COLORS = {"panel": "rgba(13,16,23,0.94)", "bg": "#0d1017", "surface2": "#1c2230", "surface3": "#242b3b", "border": "#2a3242",
                "border2": "#38425a", "text": "#e9edf5", "muted": "#98a2b3", "faint": "#6b7486", "accent": "#4c8dff",
                "ok": "#22c55e", "ok_soft": "#14321f", "warn": "#f5a524", "warn_soft": "#3a2a0c", "danger": "#ef4444",
                "danger_soft": "#3b1414", "info_soft": "#13243d"}
STY_ON = {"background": "#2e7d32", "color": "#fff", "fontWeight": "bold", "border": "3px solid #fff"}
STY_HOT = {"background": "#c62828", "color": "#fff", "fontWeight": "bold", "border": "3px solid #fff"}
STY_WARN = {"background": "#f9a825", "color": "#000", "fontWeight": "bold", "border": "3px solid #fff"}
STY_OFF = {"background": "#3a3a3a", "color": "#ccc", "border": "1px solid #666"}


def make_g1tc_televuer(base_cls, hud, bridge, hud_height: float, hud_dist: float, hud_pos, launcher_urls=(), labels=None,
                       arm_controls=False, cam=None, cam_pos=(-0.62, 0.40, 0.0), cam_height=0.26, cam_dist=1.5, on_stop=None,
                       cams=None):
    """Return a TeleVuer subclass that adds the page control panel (upper left), the pass-through HUD (upper right) and the G1 camera (upper left). The base class is not modified.
    Vuer runs in a separate (forked) process, so the only link to the parent is the hud / bridge / cam shared memory.
    arm_controls=True (g1tc_teleop.py) shows the arm row (arm start/cancel/return home) and the grip force and speed.
    Passing cam (CamFeed) shows the G1 head camera at the upper left of pass-through (mirrors the HUD, at a height that stays out of the way of hand work)."""
    import asyncio

    import numpy as np
    from vuer.schemas import Button, Hands, ImageBackground, Markdown, MotionControllers

    # Multiple cameras are supported: cams = [(CamFeed, position, plate height, title), ...]. cam=... is treated as the first one (legacy argument)
    cam_list = list(cams or [])
    if cam is not None:
        cam_list.insert(0, (cam, cam_pos, cam_height, f"{cam.label} (center of pass-through)"))

    class G1tcTeleVuer(base_cls):
        def _vuer_run(self):
            # TeleVuer.__init__ forks the Vuer child process at its end. Handlers must be registered on the child side to take effect
            self.vuer.add_handler("CLICK")(self.on_click)
            super()._vuer_run()

        async def on_click(self, event, session):
            key = event.key if hasattr(event, "key") else event.value.get("key")
            if key.startswith("cam_toggle"):                  # toggled inside the child process (the parent watches show and stops fetching)
                idx = int(key[len("cam_toggle"):] or 0)
                if idx < len(cam_list):
                    c_ = cam_list[idx][0]
                    with c_.show.get_lock():
                        c_.show.value = 0 if c_.show.value else 1
                with bridge.ver.get_lock():
                    bridge.ver.value += 1                       # redraw the panel
            elif key in HAND_REQ:
                with bridge.hand_req.get_lock():
                    bridge.hand_req.value = HAND_REQ[key]
            elif key in MODE_REQ:
                with bridge.mode_req.get_lock():
                    bridge.mode_req.value = MODE_REQ[key]
                # Make Exit work even if the parent control loop has stalled:
                # if the loop has not run for 2 s or more, this child process sends the stop to teleop directly
                if key == "mode_stop" and on_stop is not None and time.time() - bridge.alive.value > 2.0:
                    print("[page] control loop stalled; sending stop directly to teleop", flush=True)
                    rep = await asyncio.get_running_loop().run_in_executor(None, on_stop)
                    print(f"[page] stop reply: {rep}", flush=True)
            print(f"[page] click {key}", flush=True)

        def _page_elements(self, status: str, sel: dict):
            # Vuer places htmlChildren outside (as siblings of) the canvas div, which would split the screen between canvas and buttons.
            # Wrapping them in one div with position: fixed overlays them as an upper-left control panel that takes no layout space.
            # Colors follow the same rules as the launcher (8013).
            from vuer.schemas.html_components import BlockElement, span

            class Div(BlockElement):
                tag = "div"

            C = PANEL_COLORS
            lb = {**PAGE_LABELS, **(labels or {})}
            hand, grip, inv, arm = sel.get("hand", "none"), sel.get("grip", "SAFE"), sel.get("inv", False), sel.get("arm")
            armed = grip == "ARMED"
            btn = {"minHeight": "46px", "padding": "8px 12px", "margin": "0", "fontSize": "16px", "fontWeight": "600",
                   "borderRadius": "10px", "border": f"1px solid {C['border2']}", "background": C["surface3"], "color": C["text"],
                   "cursor": "pointer", "width": "100%"}

            # Always render text in a span. Putting a raw string in a div breaks client rendering and can even stop the controller stream
            def text(t, key, **st):
                return span(t, key=key, style={"display": "block", **st})

            def chip(t, key, tone="off"):
                fg, bg, bd = {"ok": ("#bbf7d0", C["ok_soft"], "#1f5a35"), "warn": ("#fde68a", C["warn_soft"], "#6a4b12"),
                              "hot": ("#fecaca", C["danger_soft"], "#7a2020"), "off": (C["muted"], C["surface2"], C["border"])}[tone]
                return span(t, key=key, style={"display": "inline-block", "padding": "3px 10px", "margin": "0 6px 6px 0",
                                               "borderRadius": "999px", "fontSize": "13px", "fontWeight": "600",
                                               "color": fg, "background": bg, "border": f"1px solid {bd}"})

            def callout(t, key, tone):
                fg, bg, bd = {"info": ("#cfe1ff", C["info_soft"], "#24426b"), "ok": ("#bbf7d0", C["ok_soft"], "#1f5a35"),
                              "warn": ("#fde68a", C["warn_soft"], "#6a4b12")}[tone]
                return text(t, key, color=fg, background=bg, border=f"1px solid {bd}", borderRadius="10px", padding="8px 12px",
                            margin="8px 0 0", fontSize="14px", fontWeight="600")

            def grid(key, cols, *items, gap="6px"):
                return Div(*items, key=key, style={"display": "grid", "gridTemplateColumns": f"repeat({cols}, minmax(0, 1fr))", "gap": gap})

            def card(key, title, *items):
                return Div(text(title, f"{key}_t", fontSize="12px", fontWeight="700", letterSpacing="0.06em", color=C["faint"],
                                margin="0 0 8px"),
                           *items, key=key, style={"background": C["surface2"], "border": f"1px solid {C['border']}",
                                                   "borderRadius": "12px", "padding": "10px 12px", "marginTop": "10px"})

            def B(t, key, on=False, tone="accent", small=False):
                st = dict(btn)
                if small:
                    st.update(minHeight="36px", padding="4px 10px", fontSize="14px")
                if on:
                    bg, fg = {"accent": (C["accent"], "#fff"), "hot": (C["danger"], "#fff"), "warn": (C["warn"], "#2b1a00"),
                              "ok": (C["ok"], "#06210f")}[tone]
                    st.update(background=bg, borderColor=bg, color=fg)
                return Button(value=t, key=key, style=st)

            def seg(key, cur, items, tone_of=lambda k: "accent"):
                """Segmented selector. items = [(value, label, button key), ...]"""
                return Div(*[B(t, k, cur == v, tone_of(v)) for v, t, k in items], key=key,
                           style={"display": "grid", "gridTemplateColumns": f"repeat({len(items)}, minmax(0, 1fr))", "gap": "4px",
                                  "background": C["bg"], "border": f"1px solid {C['border']}", "borderRadius": "12px", "padding": "4px"})

            # 1. Title and status
            chips = []
            if arm:
                chips.append(chip(f"Arm: {arm}", "badge_arm",
                                  "hot" if arm == "Tracking" else ("warn" if arm in ("Start armed", "Returning home") or "Paused" in arm else "ok")))
            if arm_controls:
                chips.append(chip("Gripper: " + ("open/close with trigger" if armed else "holding (active once in pass-through)"), "badge_grip",
                                  "hot" if armed else "ok"))
            else:
                chips.append(chip(f"Gripper: {grip}", "badge_grip", "hot" if armed else "ok"))
            chips.append(chip(f"Hand: {HAND_LABEL.get(hand, hand)}", "badge_hand", "ok" if hand != "none" else "off"))
            rows = [text(lb["title"], "g1tc_title", fontWeight="800", fontSize="17px", margin="0 0 8px", letterSpacing="0.02em"),
                    Div(*chips, key="g1tc_badges", style={"display": "flex", "flexWrap": "wrap"})]
            if sel.get("note"):
                rows.append(callout(sel["note"], "g1tc_note", "warn"))
            if arm_controls:
                # 2. End teleop (at the very top, in a prominent red)
                stop = dict(btn)
                stop.update(minHeight="52px", fontSize="17px", fontWeight="800", background=C["danger"], borderColor=C["danger"],
                            color="#fff", marginTop="10px")
                rows.append(Button(value="■ " + lb["mode_stop"], key="mode_stop", style=stop))
                # 3. How to operate
                rows.append(callout("In pass-through: arms follow only while the middle finger is squeezed / trigger opens and closes the gripper / hold left X for 1 s to return arms home",
                                    "g1tc_howto", "ok"))
                if lb.get("walk_guide"):
                    rows.append(callout(lb["walk_guide"], "g1tc_walk_guide", "info"))
            # 4. Gripper
            if not arm_controls:                     # only the standalone gripper (quest_gripper.py) keeps ARMED / SAFE
                rows.append(card("sec_grip", "GRIPPER (open/close with trigger)",
                                 grid("g1tc_row2", 3, B("ARMED (follow)", "mode_arm", armed, "hot"), B("SAFE (hold)", "mode_safe", not armed, "ok"),
                                      B(lb["mode_stop"], "mode_stop"))))
            else:
                sq, sp = sel.get("squeeze") or {}, sel.get("speed") or {}
                levels = ("weak", "mid", "strong")
                tone = lambda v: "warn" if v == "strong" else "accent"
                hands = []
                for side, word in (("right", "Right hand"), ("left", "Left hand")):
                    hands += [text(word, f"g1tc_lg_{side}", fontSize="14px", fontWeight="700", margin="6px 0 4px"),
                              grid(f"g1tc_row_gs_{side}", 2,
                                   Div(text("Grip force", f"g1tc_lp_{side}", fontSize="12px", color=C["muted"], margin="0 0 3px"),
                                       seg(f"g1tc_seg_g_{side}", sq.get(side), [(v, GRIP_WORD[v], f"grip_{side}_{v}") for v in levels], tone),
                                       key=f"g1tc_box_g_{side}"),
                                   Div(text("Speed", f"g1tc_ls_{side}", fontSize="12px", color=C["muted"], margin="0 0 3px"),
                                       seg(f"g1tc_seg_s_{side}", sp.get(side), [(v, GRIP_WORD[v], f"speed_{side}_{v}") for v in levels], tone),
                                       key=f"g1tc_box_s_{side}"), gap="10px")]
                rows.append(card("sec_grip", "GRIPPER (open/close with trigger)", *hands))
            # 4b. Joint lock (teleop only). Here you choose which joints to lock. Lock <-> release is right A (right arm) / short press of left X (left arm) in pass-through
            if arm_controls:
                locks = set(sel.get("locks") or [])
                lsel = sel.get("lock_sel") or {}
                lk = []
                for side, word, btn_word in (("right", "Right arm", "right A"), ("left", "Left arm", "left X short press")):
                    base_i = 7 if side == "right" else 0
                    chosen = set(lsel.get(side) or [])
                    locked = any(base_i <= i < base_i + 7 for i in locks)

                    def jb(j):
                        if (base_i + j) in locks:
                            return B("🔒 " + ARM_JOINT_SHORT[j], f"lock_{side}_{j}", True, "warn", small=True)
                        return B(ARM_JOINT_SHORT[j], f"lock_{side}_{j}", j in chosen, "accent", small=True)
                    lk += [Div(text(word, f"g1tc_lk_{side}", fontSize="14px", fontWeight="700", display="inline-block", margin="0 8px 0 0"),
                               chip("locked" if locked else f"{btn_word} to lock", f"g1tc_lkc_{side}", "warn" if locked else "off"),
                               key=f"g1tc_lkh_{side}", style={"margin": "8px 0 4px"}),
                           grid(f"g1tc_row_lk_{side}", 4, *[jb(j) for j in (4, 5, 6, 3)], gap="4px"),
                           Div(grid(f"g1tc_row_lk2_{side}", 4, *[jb(j) for j in (0, 1, 2)], gap="4px"), key=f"g1tc_lkg2_{side}",
                               style={"marginTop": "4px"})]
                lk.append(Div(B(f"Release all locks ({len(locks)} locked)" if locks else "No locks", "lock_clear", False, small=True),
                              key="g1tc_row_lkc", style={"marginTop": "8px"}))
                rows.append(card("sec_lock", "JOINT LOCK - choose joints here, then lock <-> release in pass-through with right A (right arm) / short press of left X (left arm)",
                                 *lk))
            # 5. Camera
            cam_items = []
            for i, (c_, _pos, _h, title) in enumerate(cam_list):
                on = bool(c_.show.value)
                err = c_.get_err() if on else ""
                cam_items.append(Div(text(title, f"g1tc_camt{i}", fontSize="13px", color=C["muted"], margin="0 0 4px"),
                                     B("● Shown - press to hide" if on else "○ Hidden - press to show", f"cam_toggle{i if i else ''}", on),
                                     *([text(err, f"g1tc_cam_err{i}", color="#fca5a5", fontSize="13px", margin="4px 0 0")] if err else []),
                                     key=f"g1tc_row_cam{i}", style={"marginTop": "8px" if i else "0"}))
            if cam_items:
                rows.append(card("sec_cam", "CAMERA", *cam_items))
            # 6. Other (rarely used)
            misc = []
            if not arm_controls:                     # the hand selection is fixed at launch from the launcher (8013), so it is not shown on the teleop control page
                misc += [text("Hand", "g1tc_l1", fontSize="12px", color=C["muted"], margin="0 0 3px"),
                         grid("g1tc_row_hand", 2, B("Both", "hand_both", hand == "both", small=True), B("Stop", "hand_none", hand == "none", small=True))]
            misc += [text("Trigger direction", "g1tc_l3", fontSize="12px", color=C["muted"], margin="6px 0 3px"),
                     grid("g1tc_row_misc", 2, B("Pull = close", "trig_close", not inv, small=True), B("Pull = open", "trig_open", inv, small=True)),
                     Div(Markdown(status, key="g1tc_status"), key="g1tc_status_box",
                         style={"fontSize": "12px", "color": C["muted"], "marginTop": "8px"}),
                     Div(Markdown("To enter pass-through, use **Pass-through** at the bottom of the screen. Launcher: " + "  ".join(f"[{u}]({u})" for u in launcher_urls),
                                  key="g1tc_launcher"), key="g1tc_launcher_box", style={"fontSize": "12px", "color": C["muted"]})]
            rows.append(card("sec_misc", "OTHER", *misc))
            panel_style = {"position": "fixed", "top": "10px", "left": "10px", "zIndex": 1000, "width": "min(520px, 94vw)",
                           "maxHeight": "94vh", "overflowY": "auto", "padding": "14px", "borderRadius": "16px",
                           "background": C["panel"], "border": f"1px solid {C['border']}", "boxShadow": "0 10px 30px rgba(0,0,0,0.45)",
                           "color": C["text"], "fontSize": "15px", "lineHeight": "1.4",
                           "fontFamily": '"Noto Sans JP","Hiragino Sans",system-ui,-apple-system,"Segoe UI",sans-serif'}
            return Div(*rows, key="g1tc_panel", style=panel_style)

        async def main_pass_through(self, session):
            if self.use_hand_tracking:
                session.upsert(Hands(stream=True, key="hands", hideLeft=True, hideRight=True), to="bgChildren")
            else:
                session.upsert(MotionControllers(stream=True, key="motionControllers", left=True, right=True), to="bgChildren")
            print("[g1tc] session started (controllers upserted)", flush=True)
            last_hud, last_page, n = -1, -1, 0
            cam_state = [{"last": -1, "shown": False, "t": 0.0} for _ in cam_list]
            blank = np.zeros((2, 2, 4), dtype=np.uint8)              # transparent image used when hiding
            while True:
                try:
                    with bridge.ver.get_lock():
                        pv = bridge.ver.value
                    if pv != last_page:
                        session.upsert(self._page_elements(bridge.get_status(), bridge.get_sel()), to="htmlChildren")
                        last_page = pv
                    if hud is not None:
                        with hud.ver.get_lock():
                            v = hud.ver.value
                        if v != last_hud:
                            with hud.buf.get_lock():
                                img = np.frombuffer(hud.buf.get_obj(), dtype=np.uint8).reshape(HUD_H, HUD_W, 4).copy()
                            # ImageBackground (same component as televuer's ego mode). HUDPlane becomes a white plate without a material,
                            # which breaks client rendering and stops the controller stream
                            session.upsert(ImageBackground(img, format="png", key="g1tc_hud", aspect=HUD_W / HUD_H, height=hud_height * HUD_H / HUD_REF_H,
                                                           distanceToCamera=hud_dist, position=list(hud_pos), interpolate=True),
                                           to="bgChildren")
                            last_hud, n = v, n + 1
                            if n <= 3:
                                print(f"[hud] upsert #{n} ver={v}", flush=True)
                    for i, (c_, c_pos, c_h, _t) in enumerate(cam_list):
                        st_ = cam_state[i]
                        ckey = f"g1tc_cam{i if i else ''}"
                        now = time.monotonic()
                        show = bool(c_.show.value)
                        with c_.ver.get_lock():
                            cv = c_.ver.value
                        if show and cv != st_["last"] and now - st_["t"] >= 1.0 / CAM_FPS:
                            with c_.buf.get_lock():
                                frame = np.frombuffer(c_.buf.get_obj(), dtype=np.uint8).reshape(c_.H, c_.W, 3).copy()
                            session.upsert(ImageBackground(frame, format="jpeg", quality=70, key=ckey, aspect=c_.W / c_.H,
                                                           height=c_h, distanceToCamera=cam_dist, position=list(c_pos),
                                                           interpolate=True), to="bgChildren")
                            st_.update(last=cv, shown=True, t=now)
                            with c_.sent.get_lock():
                                c_.sent.value += 1
                        elif not show and st_["shown"]:
                            session.upsert(ImageBackground(blank, format="png", key=ckey, aspect=1.0, height=0.001,
                                                           distanceToCamera=cam_dist, position=list(c_pos)), to="bgChildren")
                            st_["shown"] = False
                except AssertionError as e:            # "Websocket session is missing" = Quest disconnected; this session is over
                    print(f"[g1tc] session ended: {e}", flush=True)
                    return
                except Exception as e:  # noqa: BLE001
                    import traceback
                    print(f"[g1tc] ERROR {e!r}", flush=True)
                    traceback.print_exc()
                    await asyncio.sleep(2.0)
                await asyncio.sleep(0.05 if any(c_.show.value for c_, *_ in cam_list) else 0.25)

    return G1tcTeleVuer


# ---------------------------------------------------------------- helpers
def stdin_key():
    if select.select([sys.stdin], [], [], 0)[0]:
        return sys.stdin.readline().strip().lower()[:1]
    return ""


def local_ipv4s():
    """IPv4 addresses of this PC (excluding lo and tailscale). Used for the URLs shown for the Quest."""
    if shutil.which("ip"):                      # Linux
        out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True).stdout
        ips = [l.split()[3].split("/")[0] for l in out.splitlines() if " lo " not in l and "tailscale" not in l]
    elif shutil.which("ifconfig"):              # macOS (no `ip`)
        out = subprocess.run(["ifconfig"], capture_output=True, text=True).stdout
        ips = [m for m in re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", out) if not m.startswith("127.")]
    else:
        ips = []
    return ips or ["<this PC's IP>"]


def port_holder(port: int) -> str:
    """Description (ss output) of the process listening on port. Empty if the port is free."""
    if shutil.which("ss"):                      # Linux
        out = subprocess.run(["ss", "-ltnp"], capture_output=True, text=True).stdout
        return " | ".join(" ".join(l.split()[3:]) for l in out.splitlines() if f":{port} " in l)[:200]
    if shutil.which("lsof"):                    # macOS
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout
        return " | ".join(" ".join(l.split()[:2]) for l in out.splitlines()[1:])[:200]
    return ""


def check_free(port: int):
    """If started while 8012 is held by a leftover process, Vuer fails to bind but the main program keeps running and the Quest connects to the leftover."""
    who = port_holder(port)
    if who:
        sys.exit(f"refused: port {port} is in use by {who}. If it is a leftover from a previous session, stop it with `quest_gripper_cmd.py stop`, "
                 f"or find the PID with pgrep -af quest_gripper and kill it")


def install_sigterm():
    """Make SIGTERM (from timeout or kill) also run the finally block (BRAKE, Vuer child process shutdown)."""
    import signal

    def _raise(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _raise)


# ---------------------------------------------------------------- main
def main() -> int:
    if sys.platform != "linux":
        # macOS starts child processes with "spawn", which cannot pickle the locally defined TeleVuer subclass. Linux already uses fork.
        import multiprocessing
        multiprocessing.set_start_method("fork", force=True)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hand", "--side", dest="hand", choices=HAND_CHOICES, default="none",
                    help="Hand to use at startup. With none, choose later from the Quest page, terminal or IPC")
    ap.add_argument("--network-interface", default="lo", help="DDS network interface. The same value is passed to the hand server with -n")
    ap.add_argument("--server-bin", default=SERVER_BIN_DEFAULT, help="Modified hand server executable")
    ap.add_argument("--input-mode", choices=["controller", "hand"], default="controller",
                    help="controller = trigger and A/B buttons, hand = pinch (pinchValue). hand mode has no buttons, so switch from the page, terminal or IPC")
    ap.add_argument("--open-rad", type=float, default=OPEN_DEFAULT)
    ap.add_argument("--closed-rad", type=float, default=CLOSED_DEFAULT)
    ap.add_argument("--rate", type=float, default=50.0, help="Command rate in Hz")
    ap.add_argument("--max-step", type=float, default=0.1, help="Max rad the command may lead the measured angle per cycle (50 Hz x 0.1 = 5 rad/s)")
    ap.add_argument("--stale-s", type=float, default=0.5, help="Seconds after which the state is considered stalled. BRAKE when exceeded")
    ap.add_argument("--xr-stale-s", type=float, default=0.5, help="Seconds after which Quest tracking data is considered stalled. Hold the current angle when exceeded")
    ap.add_argument("--start-armed", action="store_true", help="Start in ARMED (default is SAFE)")
    ap.add_argument("--trigger-opens", action="store_true", help="Start with the trigger direction reversed (pull = open)")
    ap.add_argument("--no-ipc", action="store_true", help="Do not open the ZMQ control port")
    ap.add_argument("--no-hud", "--no-label", dest="no_hud", action="store_true", help="Do not show the pass-through HUD")
    ap.add_argument("--hud-pos", type=float, nargs=3, default=(0.62, 0.40, 0.0), metavar=("X", "Y", "Z"),
                    help="HUD position offset (camera frame: right, up, toward you; default upper right)")
    ap.add_argument("--hud-height", type=float, default=0.20, help="HUD height (in meters equivalent; smaller means a smaller plate)")
    ap.add_argument("--hud-dist", type=float, default=1.5, help="HUD distance from the camera")
    ap.add_argument("--log", default=None, help="CSV log path (default ~/g1-teleop-console/logs/quest_gripper_<timestamp>.csv)")
    ap.add_argument("--dry-run", action="store_true", help="Do not send to DDS; compute and display only")
    ap.add_argument("--fake-hand", action="store_true", help="Run everything with a fake hand without starting the hand server (no DDS)")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if not (0.0 <= args.closed_rad < args.open_rad <= 5.35):
        sys.exit("refused: require 0 <= --closed-rad < --open-rad <= 5.35")

    check_free(8012)
    install_sigterm()

    # ---- DDS (not used with the fake hand)
    if not args.fake_hand:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        ChannelFactoryInitialize(0, args.network_interface)
    server = HandServer(args.server_bin, args.network_interface)
    links = {}           # hands in use -> GripperLink / FakeGripper
    link_cache = {}      # reuse a GripperLink once created (avoids re-creating subscriptions)

    # ---- Quest (TeleVuer). Pass-through, so no images are sent. img_shape is a required argument, so a dummy value is given
    import televuer.tv_wrapper as tw
    from televuer import TeleVuerWrapper
    hud = None if args.no_hud else Hud()
    bridge = PageBridge()
    bridge.set_status("Starting")
    launcher_urls = [f"https://{ip}:8013" for ip in local_ipv4s() if not ip.startswith("192.168.123.")]
    tw.TeleVuer = make_g1tc_televuer(tw.TeleVuer, hud, bridge, args.hud_height, args.hud_dist, args.hud_pos,
                                     launcher_urls)   # this process only
    tv = TeleVuerWrapper(use_hand_tracking=(args.input_mode == "hand"), binocular=False, img_shape=(480, 640),
                         display_mode="pass-through")

    # ---- state machine and switch inputs
    state = {"mode": ARMED if args.start_armed else SAFE, "src": "init", "invert": args.trigger_opens}
    lock = threading.Lock()
    hb = {"ARMED": False, "STOP": False, "READY": False, "hand": "none", "detected": {}, "server": "", "sides": [], "q": {}, "trig": {}}

    def request(cmd: str, src: str):
        with lock:
            if state["mode"] == STOP:
                return
            if cmd == "CMD_ARM":
                state["mode"], state["src"] = ARMED, src
            elif cmd == "CMD_DISARM":
                state["mode"], state["src"] = SAFE, src
            elif cmd == "CMD_STOP":
                state["mode"], state["src"] = STOP, src
            elif cmd in ("CMD_INVERT", "CMD_TRIG_CLOSE", "CMD_TRIG_OPEN"):
                state["invert"] = {"CMD_INVERT": not state["invert"], "CMD_TRIG_CLOSE": False, "CMD_TRIG_OPEN": True}[cmd]
                print(f"\n[{src}] trigger: {'pull = open' if state['invert'] else 'pull = close'}", flush=True)
                return
            elif cmd.startswith("CMD_HAND_"):
                pending_hand.append(cmd[len("CMD_HAND_"):].lower())
                return
            print(f"\n[{src}] -> {state['mode']}", flush=True)

    pending_hand = []

    def select_hand(selection: str, src: str):
        """Switch hands. Always return to SAFE and BRAKE the current hand before swapping servers."""
        nonlocal links
        with lock:
            if state["mode"] == ARMED:
                state["mode"], state["src"] = SAFE, f"{src}-hand"
        for link in links.values():
            link.brake(0.2)
        links = {}
        print(f"\n[{src}] hand -> {selection}", flush=True)
        if args.fake_hand:
            server.selection, server.detected, server.error = selection, {s: "fake" for s in HAND_SIDES[selection]}, ""
            links = {s: FakeGripper(s) for s in HAND_SIDES[selection]}
            return
        ok = server.start(selection)
        print(server.status(), flush=True)
        if not ok:
            return
        for s in server.detected:
            if s not in link_cache:
                link_cache[s] = GripperLink(s, args.dry_run)
            links[s] = link_cache[s]
        t0 = time.monotonic()
        while any(l.state()[0] is None for l in links.values()) and time.monotonic() - t0 < 5:
            time.sleep(0.05)
        missing = [s for s, l in links.items() if l.state()[0] is None]
        if missing:
            server.error = f"no state from {missing} (check that -n {args.network_interface} is correct)"
            print(server.error, flush=True)

    ipc = None
    if not args.no_ipc:
        try:
            ipc = IpcServer(lambda c: request(c, "ipc"), lambda: dict(hb))
        except Exception as e:  # noqa: BLE001  zmq.error.ZMQError: Address already in use = a previous session is still alive
            try:
                tv.tvuer.close()
            finally:
                sys.exit(f"refused: IPC {DATA_ENDPOINT} is in use ({e}). Stop the previous session with `quest_gripper_cmd.py stop`")
        print(f"ipc: {DATA_ENDPOINT}(quest_gripper_cmd.py status|arm|disarm|stop|hand both|right|left|none)")

    log_path = args.log or os.path.expanduser(f"~/g1-teleop-console/logs/quest_gripper_{time.strftime('%Y%m%d_%H%M%S')}.csv")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "w", buffering=1)
    log.write("t,side,mode,ready,trig,target,cmd,meas,a,b\n")

    print("Open this URL in the Quest browser, choose the hand with the page buttons, then press Pass-through (do not omit ?ws=):")
    for ip in local_ipv4s():
        print(f"    https://{ip}:8012/?ws=wss://{ip}:8012")
    print(f"mode={args.input_mode} hand={args.hand} open={args.open_rad} closed={args.closed_rad} dry_run={args.dry_run} "
          f"fake_hand={args.fake_hand} log={log_path}")
    print(f"State {state['mode']}. In VR: A = SAFE/ARMED, hold B 1 s = STOP. Terminal: a=ARMED d=SAFE q=STOP r=toggle trigger direction, 1=both 2=right 3=left 0=stop server (Enter)",
          flush=True)
    if args.hand != "none":
        select_hand(args.hand, "arg")

    period = 1.0 / args.rate
    last_print, braked = 0.0, False
    toggles, stop_holds = {}, {}
    key_hand = {"1": "both", "2": "right", "3": "left", "0": "none"}
    try:
        while True:
            loop_t = time.monotonic()
            key = stdin_key()
            if key == "q":
                request("CMD_STOP", "key")
            elif key in ("a", "s"):
                request("CMD_ARM", "key")
            elif key == "d":
                request("CMD_DISARM", "key")
            elif key == "r":
                request("CMD_INVERT", "key")
            elif key in key_hand:
                pending_hand.append(key_hand[key])
            # page buttons
            hr = bridge.take(bridge.hand_req)
            if hr:
                pending_hand.append(HAND_REQ_NAME[hr])
            mr = bridge.take(bridge.mode_req)
            if mr in MODE_REQ_CMD:            # arm start/cancel (7, 8) are used only by g1tc_teleop.py
                request(MODE_REQ_CMD[mr], "page")
            while pending_hand:
                select_hand(pending_hand.pop(0), "select")
            with lock:
                mode = state["mode"]
            if mode == STOP:
                break
            d = tv.get_tele_data()
            # buttons in VR (controller mode only). With both hands, the right hand is used
            if args.input_mode == "controller" and links:
                bs = "left" if set(links) == {"left"} else "right"
                a = bool(getattr(d, f"{bs}_ctrl_aButton"))
                b = bool(getattr(d, f"{bs}_ctrl_bButton"))
                tg = toggles.setdefault(bs, Toggle())
                sh = stop_holds.setdefault(bs, Toggle())
                if tg.rising(a, loop_t):
                    request("CMD_DISARM" if mode == ARMED else "CMD_ARM", f"quest-{bs}-A")
                sh.rising(b, loop_t)
                if sh.held_for(loop_t) >= B_HOLD_S:
                    request("CMD_STOP", f"quest-{bs}-B")
            with lock:
                mode = state["mode"]
            if mode == STOP:
                break
            last_xr = getattr(tv.tvuer, "last_motion_time", None)
            xr_fresh = bool(d.motion_data_ready) and (last_xr is None or (loop_t - last_xr) <= args.xr_stale_s)
            line = []
            for s, link in links.items():
                raw = getattr(d, f"{s}_ctrl_triggerValue") if args.input_mode == "controller" else getattr(d, f"{s}_hand_pinchValue")
                trig = normalize_input(raw, args.input_mode)      # 0 = released (open), 1 = fully pulled (closed)
                q, q_t = link.state()
                if q is None or loop_t - q_t > args.stale_s:
                    if not braked:
                        print(f"\n[{s}] state stale -> BRAKE", flush=True)
                    if q is not None:
                        link.send(q, 0.0, 0.0)
                    braked = True
                    continue
                braked = False
                with lock:
                    invert = state["invert"]
                target = trigger_to_target(1.0 - trig if invert else trig, args.open_rad, args.closed_rad)
                follow = mode == ARMED and xr_fresh
                cmd = step_toward(q, target, args.max_step) if follow else q
                link.send(cmd)
                hb["q"][s], hb["trig"][s] = round(q, 3), round(trig, 3)
                line.append(f"[{s}] trig={trig:.2f} target={target:.2f} cmd={cmd:.2f} meas={q:.2f}")
                log.write(f"{loop_t:.3f},{s},{mode},{int(xr_fresh)},{trig:.3f},{target:.3f},{cmd:.3f},{q:.3f},"
                          f"{int(getattr(d, 'right_ctrl_aButton', False))},{int(getattr(d, 'right_ctrl_bButton', False))}\n")
            hb.update(ARMED=(mode == ARMED), STOP=False, READY=xr_fresh, hand=server.selection, detected=dict(server.detected),
                      server=server.status(), sides=list(links))
            if loop_t - last_print > 0.5:
                tag = "  [fake hand]" if args.fake_hand else ("  [dry-run]" if args.dry_run else "")
                xr = "XR receiving" if xr_fresh else "XR no data"
                hand_txt = HAND_LABEL[server.selection] + (f"({','.join(sorted(server.detected))})" if server.detected else "")
                inv = state["invert"]
                dir_txt = "pull = open" if inv else "pull = close"
                hb["invert"] = inv
                bridge.set_status(f"{xr}{tag}  \n{server.status()}",
                                  {"hand": server.selection, "grip": mode, "inv": inv, "note": server.error})
                if hud:
                    first = next(iter(links), None)
                    tr = hb["trig"].get(first, 0.0) if first else 0.0
                    qq = hb["q"].get(first, 0.0) if first else 0.0
                    hud.update(f"{mode}  Hand: {hand_txt}  Trigger {tr:.1f}  Angle {qq:.1f}  {xr}{tag}", mode == ARMED,
                               HUD_GUIDE_INVERT if inv else HUD_GUIDE)
                print(f"\r{mode:5s} ready={int(xr_fresh)} hand={server.selection} " + "  ".join(line) + "   ", end="", flush=True)
                last_print = loop_t
            time.sleep(max(0.0, period - (time.monotonic() - loop_t)))
    except KeyboardInterrupt:
        request("CMD_STOP", "ctrl-c")
    finally:
        print("\nBRAKE (zero gains) ...", flush=True)
        if hud:
            hud.update("STOP", False)
        bridge.set_status("Exited")
        hb.update(ARMED=False, STOP=True)
        for link in links.values():
            link.brake()
        server.stop()
        log.close()
        if ipc:
            ipc.close()
        try:
            tv.tvuer.close()
        except Exception:  # noqa: BLE001
            pass
        print(f"log: {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
