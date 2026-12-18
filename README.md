# G1 Teleop Console

A browser-based launcher ("reception" page) and teleop wrapper for the Unitree G1 with Dex1-1 grippers,
built on top of Unitree's [xr_teleoperate](https://github.com/unitreerobotics/xr_teleoperate) and a Meta Quest 3.

> **日本語の要約:** Unitree G1 + Dex1-1 を Quest 3 で操作する xr_teleoperate の周辺ツール（受付ページ、安全パッチ、グリッパー点検、
> 純正モード確認 `mode_check.py`）。**実機では未確認**（この公開版は実機なしの環境で整理しただけ）。立位・吊り下げ・安全係つきでのみ使うこと。

> **Platform:** the arm teleop and the reception page run on Linux and macOS. The **hand server** (`scripts/teleop/dex1_server/`) is a **Linux-only program**:
> it is built on the official Dex1-1 motor SDK, which Unitree ships as Linux binaries (official guide: [Dex1-1 SDK Tutorial](https://support.unitree.com/home/en/dex1-1_gripper/dex1_1)). To try the rest on a Mac without a hand, use `quest_gripper.py --fake-hand`.

## Status — read this first

- **Not verified on a real robot in this form.** The code was extracted from an internal repository and de-branded.
  Checks done: every `.py` compiles, `bash -n` passes on the shell scripts, and `mode_check_selftest.py` passes with a fake
  MotionSwitcher. On 2026-12-07 the clone, submodule and patch steps of docs/setup.md were also run on macOS and on
  Ubuntu 24.04 (both patches apply cleanly to xr_teleoperate `845b25a` / televuer `766de45`, and
  `state_watchdog_patch.py --check` passes afterwards). The Python environment install (conda 3.10), IK cache,
  `--check-only` and `quest_gripper.py --fake-hand` also ran on Ubuntu 24.04 and on macOS arm64 (see setup.md for the Mac steps).
  Against a fake robot (`mock_robot.py`: `rt/lowstate`, `rt/lowcmd` and the MotionSwitcher RPC on the loopback; no real G1) both OSes passed
  `arm_dds_check.py` (arm controller and state watchdog), `launcher_check.py` (reception page) and `teleop_flow_check.py` (the whole arm teleop,
  started and stopped with `teleop_cmd.py`), and the patched IPC answered a real round trip. The hand server built on Ubuntu 24.04.
  **Not done:** anything on hardware (a real G1, the Dex1 control box, the udev names), the Quest browser itself (page, certificate,
  controller input), the hand server driving a hand, and the hand server on macOS (Linux-only, see Platform above).
- **Safety.** The arms move as soon as teleop starts (they go slowly to the zero pose). Hang the G1, clear the arm range,
  and have a person next to the remote who can cut power. Standing only; this is not a walking-safety package
  (`--walk` exists but needs `--motion` and has had the least testing).
- **No authentication.** The reception page (8013) and teleop page (8012) listen on all interfaces and anyone who can reach
  them can start/stop teleop, put the robot into damping, release ai, and move the arms. Use a private network only
  (never a shared or public Wi-Fi), and do not port-forward.
- Provided as is, without warranty (Apache-2.0).

## Docs

- [docs/setup.md](docs/setup.md): from a fresh PC to a running launcher (install, certificate, patches, IK cache, hand server, USB, checks)
- [docs/operation.md](docs/operation.md): standing start, hanging start, walking, stopping, emergencies, terminology
- [docs/troubleshooting.md](docs/troubleshooting.md): messages and what they mean
- [docs/hand-debug.md](docs/hand-debug.md): read and move a Dex1-1 hand from a laptop without teleop (`packages/dex1-rs485`); **hackathon participants: start with its quick start**

## What is here

| Path | Role |
|---|---|
| `scripts/teleop/quest_launcher.py` | HTTPS reception page (port 8013, English / 日本語): robot state, gripper check, start/stop teleop |
| `scripts/teleop/g1tc_teleop.py` | Runs upstream `teleop_hand_and_arm.py` with the Quest page/HUD and an extended Dex1 controller (port 8012) |
| `scripts/teleop/quest_gripper.py`, `gripper_check.py`, `quest_gripper_cmd.py` | Gripper control, check, and IPC commands |
| `scripts/teleop/launch_on_damping.py` | Starts teleop when the safety person puts the robot in damping |
| `scripts/teleop/mode_check.py` | Reports/switches the arm command path (`rt/arm_sdk` vs `rt/lowcmd`) and arm-motor state. Self-written; see below |
| `scripts/teleop/g1_mode.py`, `g1_lowstate.py`, `g1_monitor.py` | FSM mode switch, low-state reader, monitor |
| `scripts/teleop/teleop_cmd.py` | Send start/stop/record to a running teleop over ZMQ IPC |
| `scripts/teleop/state_watchdog_patch.py` | Apply/revert only the state-watchdog part of the patch |
| `scripts/teleop/patches/` | Diffs against pinned upstream commits (see NOTICE) |
| `scripts/teleop/dex1_server/` | Modified Dex1-1 hand server (see its README) |
| `packages/dex1-rs485/` | Standalone Dex1-1 hand debug tool (Python CLI and browser GUI over the expansion box's serial ports; macOS and Linux). Not used by teleop. See [docs/hand-debug.md](docs/hand-debug.md) |

## Setup

The full, ordered procedure is in **[docs/setup.md](docs/setup.md)**; follow that, not a short list. In outline:

1. Clone this repository and the pinned upstreams (xr_teleoperate `845b25a` with its submodules, televuer `766de45`;
   other commits may not match the patches), and install the Python environment (Python 3.10, Ubuntu 20.04/22.04 as upstream).
2. Create the HTTPS certificate (`cert.pem` / `key.pem`) for the Quest.
3. Apply the patches (**required**: without them there is no stale-data stop, no state watchdog, and no `--no-loco`,
   which the launcher passes for the standing start). They add a `rt/lowstate` watchdog, pause on stick input loss, a stop on stale Quest data,
   a safe start (slow move to zero pose), safe exit, MotionSwitcher retries, `--no-loco`, and extra recording fields.
4. Pre-build the IK cache, build the hand server, create the USB port names `/dev/rcom_ch1` / `/dev/rcom_ch2`
   (not provided; see setup.md section 5).
5. Start the reception page and open `https://<PC IP>:8013` in the Quest browser:
   ```bash
   export G1TC_PY=<python of the environment>
   $G1TC_PY scripts/teleop/quest_launcher.py --iface <wired iface to the G1>
   ```
   `--iface` defaults to `eth0` and is not auto-detected.
Then read [docs/operation.md](docs/operation.md).

## Hand debug tool, no teleop needed

`packages/dex1-rs485` reads and moves a Dex1-1 hand from a **laptop, macOS or Linux**, straight over the expansion box's USB serial
ports: Python only, no Unitree SDK, no DDS, no robot PC. It is a different path from `scripts/teleop/dex1_server/`, the Linux-only C++ server
that teleop uses over DDS; for teleop and for the G1's PC2, use that server. Full guide: **[docs/hand-debug.md](docs/hand-debug.md)**.

> **日本語の要約:** Dex1-1 をノート PC(Mac / Linux)から直接読む・動かす Python ツール。テレオペ用の C++ サーバー(`scripts/teleop/dex1_server/`)とは別経路。
> まず `dex1 probe --transport box --no-log`(読むだけ)、次に **`dex1 gui --transport box --skip-preflight`** で Connect → Open / Close / 角度 + Go(STOP か `Esc` で停止)。
> **`--skip-preflight` を必ず付ける**(付けないと、ハンドが自分で閉じてゼロを取り直す「Run preflight」が必要になる。運営の指示: ゼロ点キャリブレーションはしない)。`dex1 preflight` / `dex1 console` は使わない。
> 角度は 0.05〜5.2 rad の中で。実機ではこの経路は未確認(モックのみ)。角度がおかしければ STOP を押してスタッフを呼ぶ。

```sh
brew install libusb                                              # macOS only. Linux: WCH's ch343 driver for the box instead (see the guide)
uv venv --python 3.12 <venv>                                     # Python 3.11+; keep the environment outside the repository
uv pip install -p <venv> -e "packages/dex1-rs485[box]"           # needs internet
<venv>/bin/dex1 selftest                                         # no hardware: frame check
<venv>/bin/dex1 probe --transport mock --no-log                  # no hardware: a simulated hand
<venv>/bin/dex1 probe --transport box --no-log                   # real box: read-only, moves nothing
<venv>/bin/dex1 gui --transport box --skip-preflight             # browser page: Connect, then Open / Close / angle + Go; STOP or Esc brakes
```

- **Always pass `--skip-preflight` at the hackathon.** The page then has no "Run preflight" and no "Auto zero" button. Without the flag, moves
  are locked until the preflight, which closes the hand by itself and sets a software zero; the organizers ask for **no zero-point calibration**.
  For the same reason do not use `dex1 preflight` or `dex1 console`.
- Stay within **0.05 to 5.2 rad** (the range the organizers checked on 12/18 with the C++ server). The tool itself accepts -0.2 to 5.2 rad;
  Open goes to 5.1 and Close to 0.1 rad; the GUI's default speed is 1.0 rad/s peak (1.5 at most).
- If an angle or MError looks wrong: **STOP, and call staff.**
- Both hands answer as motor id 7; the serial port tells them apart (macOS `/dev/cu.usbmodem*`, Linux `/dev/rcom_ch1|2` or `/dev/ttyCH343USB*`).
- **Verified on the simulated hand only** in this repository (tests and the page in a browser). The `--skip-preflight` path has not been run
  on a real hand; the real-hand records (2026-11-20, all after a preflight) are in [packages/dex1-rs485/docs/box.md](packages/dex1-rs485/docs/box.md).

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `G1TC_PY` | the running interpreter | Python used for child processes |
| `G1TC_REPO` | this repository | Where `scripts/teleop` lives |
| `G1TC_XR_DIR` | `~/g1-teleop-console/xr_teleoperate` | Patched xr_teleoperate checkout |
| `G1TC_CERT_DIR` | `$G1TC_XR_DIR/teleop/televuer` | Directory with `cert.pem` / `key.pem` |
| `G1TC_LOG_DIR` | `~/g1-teleop-console/logs` | Child process logs |
| `G1TC_WRIST_CAMS` | `none` | Wrist camera setting for `--wrist-cams` (no serial numbers are built in) |
| `G1TC_DEX1_MAX_DQ` | `2.0` | Build-time hand speed limit [rad/s] (`build.sh`) |

## Running the launcher as a service (optional)

Example `~/.config/systemd/user/g1tc-quest-launcher.service` (untested; adjust paths):

```ini
[Unit]
Description=G1 Teleop Console reception

[Service]
Environment=G1TC_PY=%h/g1-teleop-console/venv/bin/python
ExecStart=%h/g1-teleop-console/venv/bin/python %h/g1-teleop-console/repo/scripts/teleop/quest_launcher.py --iface eth0
Restart=on-failure

[Install]
WantedBy=default.target
```

## About `mode_check.py`

It checks whether Unitree's motion controller ("ai") is running, releases or re-selects it through the
`MotionSwitcherClient`, and reports whether the arm motors are enabled. The arm command topic must match the state:
controller running → `rt/arm_sdk` (teleop with `--motion`), released → `rt/lowcmd` (without). It was written from scratch
for this repository against the Unitree SDK, with the same command-line behaviour and output words that the launcher
reads (`--print`, `--print-motors`, `--release`, `--restore`). Releasing the controller makes the whole body go limp.

## Checks you can run without a robot

```bash
python3 -B -m py_compile scripts/teleop/*.py
python3 -I scripts/teleop/mode_check_selftest.py     # expect 11/11 passed
```

## License

Apache-2.0 (`LICENSE`). Upstream credits and the list of modified third-party files: `NOTICE`.
`scripts/teleop/dex1_server/` keeps Unitree's BSD-3-Clause license for the code derived from `dex1_1_service`.
`packages/dex1-rs485/` is Apache-2.0 and keeps its own `LICENSE` and `NOTICE` (attribution to Unitree's SDK for the frame layout).
