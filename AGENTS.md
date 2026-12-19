# AGENTS.md: entry point for AI coding agents

> **日本語の要約:** AI エージェント向けの入口。このリポジトリには 2 つある: ① G1 テレオペの受付・起動ツール(`scripts/teleop`、Linux)と、② ノート PC から Dex1-1 を直接読む・動かすツール(`packages/dex1-rs485`、Mac / Linux)。
> ハンドだけを扱うなら、下の「Dex1-1 hand from a laptop」の順に読む(README 全文やテレオペの文書は読まない)。
> **人が頼まない限り `dex1 preflight`・`dex1 console`・Run preflight・Auto zero を実行しない。実機のハンドは、この会話で人の了解を得てから動かす。**

## What this repository is

- **G1 teleop launcher** (`scripts/teleop/`): a reception page and wrapper around Unitree's xr_teleoperate for a G1 with Dex1-1
  grippers and a Meta Quest 3. Uses DDS and a C++ hand server (`scripts/teleop/dex1_server/`, **Linux only**).
- **Standalone Dex1-1 hand debug tool** (`packages/dex1-rs485/`): a Python CLI and browser GUI (`dex1`) that talks to a hand
  directly over Unitree's expansion box, from a **laptop, macOS or Linux**. No Unitree SDK, no DDS, no robot PC. Not used by teleop.
- The two are **different paths to the hand**. Pick one by what the person wants, then read only that part.

## Dex1-1 hand from a laptop (read or move a hand, no teleop)

Read in this order:

1. [docs/hackathon.md](docs/hackathon.md), **if it exists**: the rules of the 2026-12-19 hackathon. It may be deleted afterwards.
   Where it differs from the other pages (for example "run `dex1 preflight` first"), it wins at the event.
2. [docs/hand-debug.md](docs/hand-debug.md): install, commands, limits, what was measured.
3. [packages/dex1-rs485/docs/safety.md](packages/dex1-rs485/docs/safety.md): the limits and the automatic brake.
4. [packages/dex1-rs485/docs/box.md](packages/dex1-rs485/docs/box.md): **only** for port names, two hands, or macOS `pyusb`.

Do **not** read README.md in full, [docs/setup.md](docs/setup.md), [docs/operation.md](docs/operation.md) or
[docs/troubleshooting.md](docs/troubleshooting.md) for this task: they are for G1 teleop.

## Teleop, or anything on the robot PC

Read [scripts/teleop/dex1_server/README.md](scripts/teleop/dex1_server/README.md), [docs/setup.md](docs/setup.md),
[docs/operation.md](docs/operation.md) and [docs/troubleshooting.md](docs/troubleshooting.md). Teleop uses the C++ `dex1_server`
(Unitree motor SDK, then DDS), which is a different path from `dex1-rs485`; do not install `dex1-rs485` on an offline robot PC.
README.md "Status" lists what was never run on a real robot.

## Hard rules for agents

- **Never move a real hand without the person's go-ahead in this conversation.** Before each move, tell them to keep fingers
  clear of the hand and to be ready to press **STOP** or `Esc` (Ctrl-C for a CLI move; every move ends with a brake).
- **Never run `dex1 preflight` or `dex1 console`, and never press "Run preflight" or "Auto zero", unless the person explicitly asks.**
  They make the hand close by itself and set a software zero. The organizers of the event said: no zero-point calibration.
- Use these commands (`<venv>/bin/dex1`), read-only first:
  - `dex1 probe --transport box --no-log`: reads the hand, moves nothing.
  - `dex1 gui --transport box --skip-preflight`: the browser page, without the preflight and auto zero buttons.
  - `dex1 move --transport box --to <rad>`: one move, then brake.
- **Stay within 0.05 to 5.2 rad.** The tool accepts -0.2 to 5.2 rad and does not enforce 0.05: do not send less.
- **Start with a small move** (for example to 1.0 rad) before a full open or close.
- **If MError is not `0x0` or an angle looks wrong** (for example `q` outside about 0 to 5.2 rad, or the tool refuses to move):
  stop, do not try to fix it with the tool, and tell the person to call staff.
- **Both hands answer as motor id 7; the port tells them apart.** With two hands, `probe` stops with "more than one port answered
  as id 7" and lists the ports: that is expected. Pass `--box-port <port>` to name one hand.
- One program per port: the hand server and teleop must be stopped before this tool uses the same box.
- **Say what is verified.** The `--skip-preflight` path and `dex1 move` without a preflight were checked **on the simulated hand
  (mock) only**. On real hands (2026-11-20): read-only `probe` on Linux and Mac, and on a Mac open / close **after a preflight**.
  No hand was moved on Linux with this tool. Do not tell the person more than that.
- **Never install into the repository:** keep the virtual environment in a directory outside it.
- **Never change the safety limits or the protocol to "make it work".** A refused move or an automatic brake is a result to
  report, not a bug to patch around.

## Tests

The tests of `packages/dex1-rs485` are in [packages/dex1-rs485/tests](packages/dex1-rs485/tests). They use the simulated hand
and send nothing to hardware. `<venv>` is any directory outside the repository (Python 3.11 or newer):

```sh
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "packages/dex1-rs485[box,dev]"
<venv>/bin/pytest packages/dex1-rs485
```

`scripts/teleop` has no pytest suite; its checks are in README.md, "Checks you can run without a robot".
