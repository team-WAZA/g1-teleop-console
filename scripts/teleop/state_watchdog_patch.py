#!/usr/bin/env python3
"""Apply or revert the state-watchdog patch on xr_teleoperate.

    python3 state_watchdog_patch.py --xr-dir ~/xr_teleoperate            # apply
    python3 state_watchdog_patch.py --xr-dir ~/xr_teleoperate --dry-run  # only check that it would apply
    python3 state_watchdog_patch.py --xr-dir ~/xr_teleoperate --check    # exit code 0 if applied
    python3 state_watchdog_patch.py --xr-dir ~/xr_teleoperate --revert   # revert

What it does:
  If rt/lowstate (the robot state report) is missing for TIMEOUT seconds, stop sending rt/lowcmd and
  kill the whole process (fail-closed). Stock xr_teleoperate keeps sending during the outage and, when
  the state recovers, yanks every joint to the frozen target and saturates.

Properties:
  - Targets only the 3 G1 classes (G1_29 / G1_29 Dex1 / G1_23). H1/H2/R1 are untouched
  - Idempotent: running it twice gives the same result
  - Writes only if every edit applies (never leaves a partial patch)
  - --revert is the inverse replacement, so the file is byte-identical to the original
"""
from __future__ import annotations

import argparse
import os
import py_compile
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

# Target file (relative to xr_teleoperate)
TARGET_REL = Path("teleop") / "robot_control" / "robot_arm.py"
# Default outage threshold. rt/lowstate runs at about 1000 Hz, so 0.2 s is about 200 missed messages
DEFAULT_TIMEOUT_S = 0.2
# Allowed range. Too short misfires; too long fails to prevent the failure
TIMEOUT_MIN_S = 0.05
TIMEOUT_MAX_S = 1.0
# Marker for patched spots
MARKER = "PATCH(state-watchdog)"
# Classes to patch
TARGET_CLASSES = (
    "G1_29_ArmController",
    "G1_29_Arm_Internal_Dex1_Controller",
    "G1_23_ArmController",
)


@dataclass(frozen=True)
class Edit:
    """One replacement. scope None means the whole file; a class name limits it to that class."""
    name: str
    scope: str | None
    before: str
    after: str
    marker: str  # If this is present but after does not match, it was applied with different content


def module_block(timeout_s: float) -> str:
    """Constant and shutdown handler added at module level."""
    return f'''
# {MARKER}: if rt/lowstate is missing for this many seconds, stop sending and kill the process.
import os as _wd_os
import signal as _wd_signal
import sys as _wd_sys
import multiprocessing as _wd_mp

STATE_WATCHDOG_TIMEOUT_S = {timeout_s!r}


def _state_watchdog_fail_closed(age_s):
    """{MARKER}: stop sending and kill the process with its children. No automatic recovery."""
    _wd_sys.stderr.write(
        f"[state-watchdog] rt/lowstate lost for {{age_s:.3f}} s. Stopped sending and exiting. "
        f"Have a person check the robot state before restarting.\\n"
    )
    _wd_sys.stderr.flush()
    try:
        # Leftover child processes (e.g. the Quest web server) would keep holding port 8012
        for _child in _wd_mp.active_children():
            _wd_os.kill(_child.pid, _wd_signal.SIGKILL)
    except Exception as _e:
        _wd_sys.stderr.write(f"[state-watchdog] Failed to stop child processes: {{_e}}\\n")
        _wd_sys.stderr.flush()
    _wd_os._exit(1)
'''


MODULE_ANCHOR = "logger_mp = logging_mp.getLogger(__name__)\n"

RECV_BEFORE = (
    "                self.lowstate_sub_ready = True\n"
    "            time.sleep(0.002)\n"
)
RECV_AFTER = (
    "                self.lowstate_sub_ready = True\n"
    f"                # {MARKER}: receive time, used by the sender for the freshness check.\n"
    "                self.lowstate_last_time = time.time()\n"
    "            time.sleep(0.002)\n"
)
SEND_BEFORE = (
    "            self.msg.crc = self.crc.Crc(self.msg)\n"
    "            self.lowcmd_publisher.Write(self.msg)\n"
)
SEND_AFTER = (
    f"            # {MARKER}: no send while lowstate is stale.\n"
    '            _wd_last = getattr(self, "lowstate_last_time", None)\n'
    "            if _wd_last is not None:\n"
    "                _wd_age = time.time() - _wd_last\n"
    "                if _wd_age > STATE_WATCHDOG_TIMEOUT_S:\n"
    "                    _state_watchdog_fail_closed(_wd_age)\n"
    "\n"
    f"            self.msg.crc = self.crc.Crc(self.msg)  # {MARKER}\n"
    "            self.lowcmd_publisher.Write(self.msg)\n"
)


def build_edits(timeout_s: float) -> list[Edit]:
    """Build the list of replacements to apply."""
    edits = [Edit("module", None, MODULE_ANCHOR, MODULE_ANCHOR + module_block(timeout_s),
                  "STATE_WATCHDOG_TIMEOUT_S =")]
    for cls in TARGET_CLASSES:
        edits.append(Edit("recv", cls, RECV_BEFORE, RECV_AFTER, "self.lowstate_last_time = time.time()"))
        edits.append(Edit("send", cls, SEND_BEFORE, SEND_AFTER, "_state_watchdog_fail_closed(_wd_age)"))
    return edits


def class_span(text: str, cls: str) -> tuple[int, int]:
    """Return the class definition span (start, end). End is just before the next top-level class."""
    head = f"\nclass {cls}:"
    start = text.find(head)
    if start < 0 or text.find(head, start + 1) >= 0:
        raise ValueError(f"class {cls} not found exactly once")
    nxt = text.find("\nclass ", start + len(head))
    return start, (len(text) if nxt < 0 else nxt)


def apply_one(text: str, edit: Edit, revert: bool) -> tuple[str, str]:
    """Process one edit and return (new text, status). Raise ValueError if it cannot be applied."""
    lo, hi = (0, len(text)) if edit.scope is None else class_span(text, edit.scope)
    seg = text[lo:hi]
    src, dst = (edit.after, edit.before) if revert else (edit.before, edit.after)
    if revert:
        if seg.count(src) == 1:
            return text[:lo] + seg.replace(src, dst) + text[hi:], "reverted"
        if edit.marker not in seg:
            return text, "not-applied"
        raise ValueError("Patch does not have the expected form (hand-edited, or applied with a different value)")
    if seg.count(dst) == 1:
        return text, "already"
    if edit.marker in seg:
        raise ValueError("Applied with different content. Revert with --revert, then apply again")
    if seg.count(src) != 1:
        raise ValueError(f"Found {seg.count(src)} places to patch (expected 1). Check the xr_teleoperate version")
    return text[:lo] + seg.replace(src, dst) + text[hi:], "applied"


def detect_timeout(text: str) -> float | None:
    """Read the outage threshold from an already-patched file."""
    m = re.search(r"^STATE_WATCHDOG_TIMEOUT_S = ([0-9.]+)$", text, re.M)
    return float(m.group(1)) if m else None


def process(text: str, timeout_s: float, revert: bool) -> tuple[str, list[tuple[Edit, str]]]:
    """Process every edit. Raise ValueError if any fails (nothing is written)."""
    results: list[tuple[Edit, str]] = []
    # When reverting, process in reverse order (classes first, then module)
    edits = build_edits(timeout_s)
    for edit in (reversed(edits) if revert else edits):
        try:
            text, status = apply_one(text, edit, revert)
        except ValueError as e:
            raise ValueError(f"{edit.name} [{edit.scope or 'module'}]: {e}") from e
        results.append((edit, status))
    return text, results


def is_applied(xr_dir: Path) -> bool:
    """Whether the state watchdog is in place in every target class (also used by launch_on_damping.py).

    Judged by the pieces that matter, not by exact text: the patch in patches/ and this script's own edit
    carry different module-level helper bodies, and either one must count as applied.
    """
    path = xr_dir / TARGET_REL
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    n = len(TARGET_CLASSES)
    return (
        MARKER in text
        and detect_timeout(text) is not None
        and text.count("def _state_watchdog_fail_closed(") == 1
        and text.count("self.lowstate_last_time = time.time()") == n
        and text.count("_state_watchdog_fail_closed(_wd_age)") == n
    )


def write_atomic(path: Path, text: str) -> None:
    """Check syntax, then replace the file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".wd_", suffix=".py")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        py_compile.compile(tmp, doraise=True)
        os.chmod(tmp, path.stat().st_mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--xr-dir", type=Path, default=Path.home() / "xr_teleoperate",
                   help="location of xr_teleoperate (default: ~/xr_teleoperate)")
    p.add_argument("--timeout-s", type=float, default=None,
                   help=f"outage threshold in seconds (default {DEFAULT_TIMEOUT_S}; {TIMEOUT_MIN_S} to {TIMEOUT_MAX_S})")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="do not write")
    mode.add_argument("--check", action="store_true", help="exit 0 if applied everywhere, otherwise 1")
    mode.add_argument("--revert", action="store_true", help="revert the patch")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    path = (args.xr_dir.expanduser() / TARGET_REL)
    if not path.is_file():
        print(f"[state-watchdog] ❌ Not found: {path}")
        return 1
    if args.check:
        ok = is_applied(args.xr_dir.expanduser())
        print(f"[state-watchdog] {'✅ Applied' if ok else '❌ Not applied or incomplete'}: {path}")
        return 0 if ok else 1

    text = path.read_text(encoding="utf-8")
    current = detect_timeout(text)
    timeout_s = args.timeout_s if args.timeout_s is not None else (current or DEFAULT_TIMEOUT_S)
    if not (TIMEOUT_MIN_S <= timeout_s <= TIMEOUT_MAX_S):
        print(f"[state-watchdog] ❌ --timeout-s must be {TIMEOUT_MIN_S} to {TIMEOUT_MAX_S}: {timeout_s}")
        return 1
    try:
        new_text, results = process(text, timeout_s, args.revert)
    except ValueError as e:
        print(f"[state-watchdog] ❌ Nothing written: {e}")
        return 1
    for edit, status in results:
        print(f"  {edit.name:6s} {edit.scope or '(module)':36s} {status}")
    if new_text == text:
        print("[state-watchdog] No changes")
        return 0
    if args.dry_run:
        print("[state-watchdog] --dry-run: not writing")
        return 0
    write_atomic(path, new_text)
    print(f"[state-watchdog] {'Reverted' if args.revert else f'Applied ({timeout_s} s)'}: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
