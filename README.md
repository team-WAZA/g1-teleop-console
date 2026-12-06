# G1 Teleop Console

A browser-based launcher ("reception" page) and teleop wrapper for the Unitree G1 with Dex1-1 grippers,
built on top of Unitree's [xr_teleoperate](https://github.com/unitreerobotics/xr_teleoperate) and a Meta Quest 3.

> **日本語の要約:** Unitree G1 + Dex1-1 を Quest 3 で操作する xr_teleoperate の周辺ツール（受付ページ、安全パッチ、グリッパー点検、
> 純正モード確認 `mode_check.py`）。**実機では未確認**（この公開版は実機なしの環境で整理しただけ）。立位・吊り下げ・安全係つきでのみ使うこと。

## Status — read this first

- **Not verified on a real robot in this form.** The code was extracted from an internal repository and de-branded.
  Checks done: every `.py` compiles, `bash -n` passes on the shell scripts, and `mode_check_selftest.py` passes with a fake
  MotionSwitcher. **Not done:** C++ build of the hand server, applying the patches to the pinned upstream commits,
  running the launcher or teleop, anything on hardware.
- **Safety.** The arms move as soon as teleop starts (they go slowly to the zero pose). Hang the G1, clear the arm range,
  and have a person next to the remote who can cut power. Standing only; this is not a walking-safety package
  (`--walk` exists but needs `--motion` and has had the least testing).
- Provided as is, without warranty (Apache-2.0).

## Docs

- [docs/setup.md](docs/setup.md): from a fresh PC to a running launcher (install, certificate, patches, IK cache, hand server, USB, checks)
- [docs/operation.md](docs/operation.md): standing start, hanging start, walking, stopping, emergencies, terminology
- [docs/troubleshooting.md](docs/troubleshooting.md): messages and what they mean

## What is here

| Path | Role |
|---|---|
| `scripts/teleop/quest_launcher.py` | HTTPS reception page (port 8013): robot state, gripper check, start/stop teleop |
| `scripts/teleop/g1tc_teleop.py` | Runs upstream `teleop_hand_and_arm.py` with the Quest page/HUD and an extended Dex1 controller (port 8012) |
| `scripts/teleop/quest_gripper.py`, `gripper_check.py`, `quest_gripper_cmd.py` | Gripper control, check, and IPC commands |
| `scripts/teleop/launch_on_damping.py` | Starts teleop when the safety person puts the robot in damping |
| `scripts/teleop/mode_check.py` | Reports/switches the arm command path (`rt/arm_sdk` vs `rt/lowcmd`) and arm-motor state. Self-written; see below |
| `scripts/teleop/g1_mode.py`, `g1_lowstate.py`, `g1_monitor.py` | FSM mode switch, low-state reader, monitor |
| `scripts/teleop/teleop_cmd.py` | Send start/stop/record to a running teleop over ZMQ IPC |
| `scripts/teleop/state_watchdog_patch.py` | Apply/revert only the state-watchdog part of the patch |
| `scripts/teleop/patches/` | Diffs against pinned upstream commits (see NOTICE) |
| `scripts/teleop/dex1_server/` | Modified Dex1-1 hand server (see its README) |

## Setup

1. Check out the pinned upstreams (other commits may not match the patches):
   ```bash
   git clone https://github.com/unitreerobotics/xr_teleoperate ~/g1-teleop-console/xr_teleoperate
   git -C ~/g1-teleop-console/xr_teleoperate checkout 845b25a
   # televuer: use the copy that xr_teleoperate pulls in (teleop/televuer), at 766de45
   git -C ~/g1-teleop-console/xr_teleoperate/teleop/televuer checkout 766de45
   ```
2. Apply the patches (**required**: without them there is no stale-data stop, no state watchdog, and no `--no-loco`,
   which the launcher passes):
   ```bash
   git -C ~/g1-teleop-console/xr_teleoperate apply --check <this-repo>/scripts/teleop/patches/xr_teleoperate-845b25a-g1tc.patch
   git -C ~/g1-teleop-console/xr_teleoperate apply         <this-repo>/scripts/teleop/patches/xr_teleoperate-845b25a-g1tc.patch
   git -C ~/g1-teleop-console/xr_teleoperate/teleop/televuer apply <this-repo>/scripts/teleop/patches/televuer-766de45-g1tc.patch
   ```
   The patches add safety and operations changes: a `rt/lowstate` watchdog (stops sending commands and exits when the
   state stops arriving), pause on stick input loss, a stop on stale Quest data, a safe start (slow move to zero pose),
   safe exit, speed restore, MotionSwitcher retries, `--no-loco`, and extra recording fields. Each changed site has a `PATCH` tag.
3. Install Python dependencies (xr_teleoperate's, plus `aiohttp`, `pyzmq`, `unitree_sdk2py`) in one environment and point
   `G1TC_PY` at its interpreter.
4. Build the hand server: `bash scripts/teleop/dex1_server/setup_pc.sh` (needs the C++ toolchain and `unitree_sdk2`).
   The speed limit defaults to the official 2.0 rad/s; see `scripts/teleop/dex1_server/README.md` to raise it.
5. Start the reception page and open `https://<PC IP>:8013` in the Quest browser (accept the certificate warning once):
   ```bash
   $G1TC_PY scripts/teleop/quest_launcher.py --iface <wired iface to the G1>
   ```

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
python3 -m py_compile scripts/teleop/*.py
python3 -I scripts/teleop/mode_check_selftest.py     # expect 11/11 passed
```

## License

Apache-2.0 (`LICENSE`). Upstream credits and the list of modified third-party files: `NOTICE`.
`scripts/teleop/dex1_server/` keeps Unitree's BSD-3-Clause license for the code derived from `dex1_1_service`.
