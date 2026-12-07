# Setup

Read the [README](../README.md) first (status and safety). This page gets a fresh PC to the point where
`quest_launcher.py` runs. Every step says where the information comes from:

- **[upstream]** quoted from Unitree's README at the pinned commit (we did not run it ourselves)
- **[code]** read from the code in this repository (not run on a robot)
- **[unverified]** a gap nobody has confirmed. Do not guess; check with the robot or Unitree's documentation.

## 0. What you need

| Item | Notes |
|---|---|
| Unitree G1 (29 DoF) with Dex1-1 grippers | `G1_23` is accepted by the scripts but nothing here was checked on it [code] |
| Hanging rig (harness/stand) and the Unitree remote | Required for the first tests. See [operation.md](operation.md) |
| Ubuntu PC wired to the G1 | Upstream was tested on Ubuntu 20.04 / 22.04 [upstream] |
| Meta Quest 3 | Opens a web page; no app to install. Must reach the PC over the network |
| Dex1-1 control box (USB serial) | Connected to the PC, powered separately (24 V) [code] |

Network layout. Upstream's examples use: PC2 (the robot's development computer) = `192.168.123.164`, and a host PC
= `192.168.123.2` on the robot's wired network [upstream]. Your own addresses may differ; the only value the scripts need is
the **name of the wired interface** (e.g. `eth0`, `enp3s0`): find it with `ip -br addr`. Whether your G1 firmware uses
the same subnet is **[unverified]**. The address the **Quest** uses (`<PC IP>` in the URLs below) is the PC's address on the
network the Quest is on (e.g. Wi-Fi); it is not necessarily on `192.168.123.x`. The Quest and the PC must reach each other.

## 1. Python environment and upstream code

Clone this repository first (all later paths assume it is at `~/g1-teleop-console/repo`):

```bash
mkdir -p ~/g1-teleop-console
git clone https://github.com/team-WAZA/g1-teleop-console ~/g1-teleop-console/repo
```

```bash
# [upstream] README section 1.1 (pinned: xr_teleoperate 845b25a)
conda create -n tv python=3.10 pinocchio=3.1.0 numpy=1.26.4 -c conda-forge
conda activate tv
cd ~/g1-teleop-console
git clone https://github.com/unitreerobotics/xr_teleoperate.git
cd xr_teleoperate
git checkout 845b25a
git submodule update --init --depth 1
cd teleop/teleimager && pip install -e . --no-deps && cd ../..
cd teleop/televuer && git rev-parse --short HEAD && pip install -e . && cd ../..
```

`git rev-parse --short HEAD` inside `televuer` must print `766de45`: xr_teleoperate `845b25a` records that commit for the submodule, and our
patch is made against it. Do not `git checkout` another commit (a `--depth 1` submodule may not contain it). If the hash differs, stop: the patch may not apply (see section 3).

```bash
# [upstream] README section 1.2
cd ~/g1-teleop-console
git clone https://github.com/unitreerobotics/unitree_sdk2_python.git
cd unitree_sdk2_python && pip install -e .
```

Upstream notes the SDK commit must be new enough for your xr_teleoperate version (see its README, Note 1, and follow the
commit it names). `unitree_sdk2` (C++, used by the hand server, section 5) is built for x86_64 or aarch64 with cmake [upstream].

Upstream's README at the pinned commit does not list everything the code imports. These extra steps were needed
(run inside the `tv` environment; found on a clean Ubuntu 24.04 + conda Python 3.10 install on 2026-12-07, not on a robot):

```bash
cd ~/g1-teleop-console/xr_teleoperate
pip install -r requirements.txt                        # meshcat (IK), rerun-sdk, matplotlib, sshkeyboard
pip install -e teleop/robot_control/dex-retargeting    # submodule; imported by the hand controller
pip install "params-proto==2.13.2"                     # see below
pip install aiohttp pyzmq pyyaml                       # this project's launcher; pyyaml is needed by teleimager
```

`params-proto` is pinned because `vuer 0.0.60` (pulled in by televuer) requires `>=2.13.0` but breaks with the current 3.x
(`ImportError: cannot import name 'Vuer' from 'vuer'`, hidden behind a message that tells you to `pip install 'vuer[all]'`, which does not help).
`pip` may warn about `pin 2.7.0` next to conda's `pinocchio 3.1.0`; both coexist and `import pinocchio` reports 3.1.0.
`pip check` should print `No broken requirements found.`

Use **one** environment for everything and point `G1TC_PY` at its interpreter:

```bash
export G1TC_PY=$(conda run -n tv which python)
```

`export` is per shell: set `G1TC_PY` again in every new terminal (or put it in your shell profile).

### macOS (Apple silicon)

Verified 2026-12-07 on macOS arm64 for the environment, IK cache, `--check-only` and `quest_gripper.py --fake-hand`
(not for the robot, hand server, launcher or arm teleop). Use conda-forge, not pip, for pinocchio: PyPI's `pin` has no 3.1.0,
and conda-forge's `pinocchio=3.1.0` brings `casadi`. `nlopt` must come from conda too (pip would try to build 2.6.2 from source and fail):

```bash
# micromamba works as well as conda: https://mamba.readthedocs.io (single binary)
micromamba create -n tv python=3.10 pinocchio=3.1.0 numpy=1.26.4 "nlopt=2.7.1" -c conda-forge --override-channels
```

Then continue with the same `pip` steps as above. Use `--network-interface lo0` (macOS names the loopback `lo0`). The scripts also use
`/tmp/` socket files instead of Linux abstract sockets (`ipc://@...`) on macOS, and the xr_teleoperate patch makes upstream's `teleop/utils/ipc.py` do the same,
so the arm teleop's `--ipc` / `teleop_cmd.py` / the launcher agree on both OSes. On macOS the ZMQ IPC (hand and arm) was exercised with a real
server/client round trip on 2026-12-07; the robot side was checked only against a fake robot (section 6), not a real G1: **[unverified]** on hardware.

## 2. HTTPS certificate (needed for the Quest)

```bash
# [upstream] README section 1.1, Quest/Pico variant. Run inside xr_teleoperate/teleop/televuer
cd ~/g1-teleop-console/xr_teleoperate/teleop/televuer
openssl req -x509 -nodes -days 365 -newkey rsa:2048 -keyout key.pem -out cert.pem
```

`openssl` asks for country, organisation and so on. The answers are not checked for a self-signed test certificate; pressing
Enter for each is fine. The certificate lasts 365 days; regenerate it when the Quest browser starts refusing it.

`quest_launcher.py` reads `cert.pem` / `key.pem` from this directory by default (`G1TC_CERT_DIR` to change) [code].
The first time, the Quest browser shows a certificate warning for each port you open (8012 and 8013); accept it.

## 3. Apply the patches (required)

```bash
cd ~/g1-teleop-console/xr_teleoperate
git apply --check ~/g1-teleop-console/repo/scripts/teleop/patches/xr_teleoperate-845b25a-g1tc.patch   # prints nothing if OK
git apply         ~/g1-teleop-console/repo/scripts/teleop/patches/xr_teleoperate-845b25a-g1tc.patch
cd teleop/televuer
git apply --check ~/g1-teleop-console/repo/scripts/teleop/patches/televuer-766de45-g1tc.patch
git apply         ~/g1-teleop-console/repo/scripts/teleop/patches/televuer-766de45-g1tc.patch
```

If `--check` fails, your upstream commit is not the pinned one. Do not force the patch; fix the checkout.
Check that the watchdog patch is in place (exit code 0 means applied) [code]:

```bash
python3 ~/g1-teleop-console/repo/scripts/teleop/state_watchdog_patch.py --xr-dir ~/g1-teleop-console/xr_teleoperate --check; echo $?
```

## 4. Pre-build the IK cache (required before the first launch)

`launch_on_damping.py` refuses to start without it. Without the cache, the first start stalls the robot for about a minute [code].

```bash
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/prebuild_ik_cache.py --xr-dir ~/g1-teleop-console/xr_teleoperate --arm G1_29
```

No robot is needed. It writes `teleop/g1_29_model_cache.pkl`.

## 5. Dex1-1 hand server

```bash
# [upstream dex1_1_service README] system packages
# (run these yourself; they need root)
sudo apt update
sudo apt install libserialport-dev libspdlog-dev libboost-all-dev libyaml-cpp-dev libfmt-dev
# [code] clones the official repos and builds the modified server (cmake and a C++ toolchain are needed)
bash ~/g1-teleop-console/repo/scripts/teleop/dex1_server/setup_pc.sh
```

Output: `~/g1-teleop-console/dex1/dex1_port_mapped/bin/dex1_1_gripper_server` (where the launcher looks).
The speed limit is 2.0 rad/s unless you rebuild with `G1TC_DEX1_MAX_DQ` (see `scripts/teleop/dex1_server/README.md`).
On 2026-12-07 `setup_pc.sh` built the server on Ubuntu 24.04 (the apt packages above, `dex1_1_service` `ced3216`; `ldd` shows no missing library), and with
`DEX1_DETECT_ONLY=1` and no box attached it started and reported the missing port. Running it against the real control box is **[unverified]**.
If a port named in `DEX1_PORTS` does not exist, the server aborts with an `IOException` (core dump) instead of skipping it; use `-` to skip a side
(`DEX1_PORTS=-,-` then reports `Motors not found`). It is a Linux-only program: it does not build on macOS, because the official motor SDK ships only Linux binaries. On a Mac use `quest_gripper.py --fake-hand`.

### Differences from Unitree's official guide

Compared with the [Dex1-1 SDK Tutorial](https://support.unitree.com/home/en/dex1-1_gripper/dex1_1):

- **Motor ID and side.** The official server assumes ID 0 = right and ID 1 = left. **Check the motor ID of each hand individually; do not assume it.**
  The hands this was prepared with both answered as ID 7, so this server searches IDs 0-14 and decides the side by serial port (first port in `DEX1_PORTS` = right, second = left).
  Run `DEX1_DETECT_ONLY=1 <work>/dex1_port_mapped/bin/dex1_1_gripper_server -n lo` and read the detected ID and port of every hand before the first move.
- **unitree_sdk2 is not installed system-wide.** The official guide runs `sudo make install` for unitree_sdk2. `build.sh` instead points at the cloned `unitree_sdk2` directory
  (`-I` and `-L` flags), so no `sudo make install` is needed. The official FAQ error `unitree/idl/go2/MotorCmds_.hpp: No such file or directory`
  means those headers were not found; here it means the unitree_sdk2 clone is missing or in the wrong place (`build.sh` checks and says so).

### USB ports

The code expects fixed device names: **right hand = `/dev/rcom_ch1`, left hand = `/dev/rcom_ch2`** [code]. These are not
created by this repository. The original setup used a udev rules file for the control box plus the `ch343` driver; that
rules file is **not included** here because it depends on the box's USB topology.
You need to create the names yourself, for example with a udev rule that matches your box's two USB serial ports and
adds `SYMLINK+="rcom_ch1"` / `SYMLINK+="rcom_ch2"`. The USB vendor/product IDs and the driver (`ch343` or the box's
own) are specific to your box and are **not** given here; read them with `udevadm info -a -n /dev/ttyCH343USB0` (or the
port your box shows up as) and do not guess them. To tell which port is which hand without moving anything, run
`DEX1_DETECT_ONLY=1` (dex1_server/README.md) or `gripper_check.py inspect`, and compare the reported hand with the one you
touched (the hand's q changes when you move it by hand). Which physical channel (CH1/CH2) is which hand must be checked on your
hardware: **[unverified]**. Note upstream detects the side by motor ID, while this modified server decides by port.

Check that the hand server sees the hands (no motion) [code]:

```bash
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/gripper_check.py inspect --side both --iface <wired-iface>
```

The last line starts with `OK:` or `NG:`. On `NG`, check 24 V, the USB cables and the port names above. For MError 0x8, unplug and replug the box's AC adapter (power-cycle 24 V).

**Calibration** (`gripper_check.py calibrate`; do not run it until `inspect` shows `OK`) writes the zero point to the motor. A person must close each hand firmly by hand first, and nothing may be between the fingers.
After calibrating, run `inspect` and check that the angle is near 0 with the hand closed (see the `gripper_check.py` docstring).

## 6. Check the installation without a robot

```bash
python3 -B -m py_compile ~/g1-teleop-console/repo/scripts/teleop/*.py
python3 -I ~/g1-teleop-console/repo/scripts/teleop/mode_check_selftest.py        # expect 11/11 passed
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/g1tc_teleop.py --network-interface lo --check-only
```

`--check-only` [code] applies the in-process replacements and exits before touching the robot; it prints lines starting
with `check-only:`. It printed two `check-only:` lines and exited 0 with `--network-interface lo` on a PC without a robot
(Ubuntu 24.04, conda Python 3.10, 2026-12-07). 
**Fake-robot check** (no robot; DDS on the loopback; `--iface lo` on Linux, `lo0` on macOS):

```bash
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/arm_dds_check.py --iface lo --xr-dir ~/g1-teleop-console/xr_teleoperate
```

It starts `mock_robot.py` (publishes `rt/lowstate`, listens to `rt/lowcmd`) and runs the patched `G1_29_ArmController` against it:
the controller must send `rt/lowcmd` at about 250 Hz with a valid CRC and move the arm to a small target; when the fake `rt/lowstate`
stops, the controller must exit with code 1 (state watchdog) and kill its child process. Expect `8/8 passed`.
This ran on Ubuntu 24.04 and on macOS arm64 on 2026-12-07. The fake robot is not a model of the real one (no latency or noise; it answers the
MotionSwitcher calls `CheckMode` / `SelectMode` / `ReleaseMode` with simple state), so it shows the wiring and the stop logic, not behaviour on hardware.

Two more checks use the same fake robot (also `--iface lo` / `lo0`; each prints PASS/FAIL lines and ends with `N/N passed`):

```bash
# whole arm teleop: starts g1tc_teleop.py, waits for "Press [r] to start", drives it with teleop_cmd.py status / start / stop, expects exit 0 and 7/7
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/teleop_flow_check.py --iface lo --xr-dir ~/g1-teleop-console/xr_teleoperate
# reception page: starts quest_launcher.py on port 18013 and GETs its pages over HTTPS (read-only, presses no button), and checks the EN/日本語 switch, expects 12/12
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/launcher_check.py --iface lo --xr-dir ~/g1-teleop-console/xr_teleoperate
```

`teleop_flow_check.py` has no Quest and no hand (`--hand none`): it does not exercise the Quest page, the camera or the grippers.
All three checks passed on Ubuntu 24.04 and macOS arm64 on 2026-12-07 (the flow check three times in a row on each). To rehearse the Quest page without any motion, see operation.md section E
(`quest_gripper.py --fake-hand`; it served HTTPS on 8012 and answered 200 there).
The language switch added later (12 checks in `launcher_check.py`, `i18n_check.py`) was run on macOS only; it has not been re-run on Linux.

## 7. Start the reception page

```bash
export G1TC_PY=...                       # from section 1
$G1TC_PY ~/g1-teleop-console/repo/scripts/teleop/quest_launcher.py --iface <wired-iface>
```

On the Quest browser open `https://<PC IP>:8013`.

The page is in English or Japanese. Press **EN** / **日本語** in the header (it sets the cookie `g1tc_lang`); with no cookie the browser's
`Accept-Language` decides, and English is the fallback. Only this page is translated: the teleop page (8012), the terminal messages and the
output of the gripper check shown in the page's *Output* box stay English. The Japanese was written by the author of this repo, not reviewed by a native
reader. After adding text to `quest_launcher.py`, run `python3 -I scripts/teleop/i18n_check.py` to list English text that has no Japanese yet.

Then go to [operation.md](operation.md).
