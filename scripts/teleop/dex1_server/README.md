# Dex1-1 hand server (modified)

Source of the `dex1_1_gripper_server` that `g1tc_teleop.py`, `gripper_check.py` and `quest_gripper.py` start.
It is a modified copy of Unitree's [dex1_1_service](https://github.com/unitreerobotics/dex1_1_service) (BSD-3-Clause, see `LICENSE`). Unitree's guide: [Dex1-1 SDK Tutorial](https://support.unitree.com/home/en/dex1-1_gripper/dex1_1).

| File | Content |
|---|---|
| `main.cpp` | The modified server source |
| `main.cpp.diff` | Diff from the official `main.cpp` at `ced3216` (applies cleanly with `patch`) |
| `build.sh` | Copies the official service, drops in this `main.cpp`, builds it |
| `setup_pc.sh` | Clones the official `dex1_1_service` and `unitree_sdk2`, then runs `build.sh` (once per PC) |
| `LICENSE` | Unitree's license (BSD-3-Clause) |

**Build checked on 2026-12-07** (Ubuntu 24.04, `dex1_1_service` `ced3216`, `setup_pc.sh` end to end). It was not run against a real control box:
the changes below were used on a real robot before publication, but this exact `main.cpp` (including the compile-time speed limit)
has not driven a hand since. With a port missing it aborts with an `IOException`; pass `-` for a side you do not have (`DEX1_PORTS=-,-`).

**Linux only.** The official motor SDK (`libUnitreeMotorSDK_*.so`) is shipped as Linux ELF binaries without source, so this server cannot be built on macOS
(checked 2026-12-07). Use `quest_gripper.py --fake-hand` there.

## Changes from the official server

1. **Hand IDs and left/right are decided by port. Check each hand's motor ID individually; do not assume 0 / 1.** The official server searches IDs 0–1 and decides left/right by ID.
   Our two hands both have ID 7, so this version searches IDs 0–14 and decides sides by port
   (first port = right, second = left; `DEX1_PORTS="<right>,<left>"`, `-` to skip a side).
   Symlinked ports are resolved with `realpath`. `DEX1_DETECT_ONLY=1` detects and exits.
2. **Command rate limit and range.** The commanded angle is clamped to `kQMin`–`kQMax` (0.05–5.2 rad) and moved at most
   `kMaxDq × elapsed time` per cycle. No force (kp = kd = 0) until the first state arrives.
3. **State carries temperature and MError** (`MotorStates_` `temperature` and `reserve[0]`).
   `sendRecv` failures and MError changes are logged.
4. **Zero-initialised commands/state**, so detection never moves the hand.

## Speed limit (`kMaxDq`)

**The default is 2.0 rad/s, same as the official server** (one full-stroke round trip takes about 5 s or more).
It is a compile-time value; there is no runtime override.

```bash
bash scripts/teleop/dex1_server/build.sh                        # 2.0 rad/s
G1TC_DEX1_MAX_DQ=5.5 bash scripts/teleop/dex1_server/build.sh   # raise it deliberately
```

The client offers three speed tiers: weak 1.8 / mid 3.6 / strong 5.0 rad/s (`SPEED` in `gripper_check.py`, `GRIP_SPEED` in `g1tc_teleop.py`).
**The effective speed is `min(tier, kMaxDq)`.** With the default 2.0, "mid" and "strong" are clamped to 2.0.
With 5.5, a round trip takes about 5.7 / 2.9 / 2.1 s (weak / mid / strong). A faster hand closes faster on whatever is in it:
raise the limit only with the gripper clear of people and objects you care about.

## Build

```bash
bash scripts/teleop/dex1_server/setup_pc.sh      # first time on a PC (clones the official repos)
bash scripts/teleop/dex1_server/build.sh         # rebuild after editing main.cpp
```

- Stop the hand server first (`build.sh` refuses to run while it is running).
- The previous binary is kept as `bin/dex1_1_gripper_server.<date>.bak`.
- To check detection only: `DEX1_DETECT_ONLY=1 <work>/dex1_port_mapped/bin/dex1_1_gripper_server -n lo`
- The gripper box USB ports (`/dev/rcom_ch1`, `/dev/rcom_ch2`) and the `ch343` driver are set up separately.
