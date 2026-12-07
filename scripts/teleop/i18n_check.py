#!/usr/bin/env python3
"""List English texts in quest_launcher.py that have no Japanese in i18n.py. Exits 1 if any. No robot, no SDK.

    python3 -I scripts/teleop/i18n_check.py

It scans the string constants of quest_launcher.py that look like a sentence shown on the page. An f-string is checked with every {value}
replaced by "1", so it must match one of the RULES in i18n.py. Text that is not shown on the page (log lines, command-line help, CSS) is listed
in IGNORE below.
"""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import i18n  # noqa: E402

# Not shown on the page, or shown as given (output of another program, a product name).
IGNORE = {
    "G1 Teleop Console",
    "Reception server: from the Quest browser, view G1 state, run gripper checks, and start/stop teleop (g1tc_teleop.py).",
    "Wired interface to G1 (used to start arm + gripper)",
    "Now: 1",                      # the tail of "<message> Now: <state>"; the whole sentence is covered by a rule
    "[launch] ❌",                  # a marker searched for in launch_on_damping.py's output
    "1 / 1",                       # the label "<operation> / <side>"; its parts are translated one by one
    "Already in debug state",      # a keyword searched for in mode_check.py's output, not shown
    "Python processes whose command line contains pattern (judged by executable). A shell whose command line merely contains the same string is not counted.",
}
SKIP_PREFIX = ("[quest_launcher]", "--- ", "ipc://", "scripts/", "SerialPort")


def sample(node):
    """The text of a constant or an f-string (values replaced by X), or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "1" for v in node.values)
    return None


def candidates(tree):
    inside_joined = set()
    docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for v in node.values:
                inside_joined.add(id(v))
    for node in ast.walk(tree):
        if id(node) in inside_joined or id(node) in docstrings:
            continue
        text = sample(node)
        if text is None:
            continue
        raw, text = text, text.strip()
        if (len(text.split()) < 2 or "<style" in text or "<!doctype" in text or text.startswith(SKIP_PREFIX)
                or re.search(r"[{};]|^\s*[-\w.]+\(", text) and "<b>" not in text and "{" not in text):
            continue
        if "\n" in text or text in IGNORE or text.startswith(("<", "/", "~")) or "\\n" in text:
            continue
        if re.fullmatch(r"[a-z_]+", text.split()[0]) and not text[0].isupper():
            continue
        yield node.lineno, raw


def main() -> int:
    with open(os.path.join(HERE, "quest_launcher.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    i18n.set_lang("ja")
    missing, seen = [], set()
    for line, text in candidates(tree):
        if text in seen:
            continue
        seen.add(text)
        if "{" in text and "}" in text:                       # a tf() template: the JA key is the template itself
            ok = text in i18n.JA
        else:                                                 # a text that ends in ": " continues with a value in the code
            ok = any(i18n._translate(v) is not None for v in (text, text.strip(), text + "1", text.strip() + " 1"))
        if not ok:
            missing.append((line, text))
    for line, text in missing:
        print(f"MISSING line {line}: {text[:110]}")
    print(f"\n{len(seen) - len(missing)}/{len(seen)} texts have a Japanese translation")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
