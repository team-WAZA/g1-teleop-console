# Operation

**Not verified on a real robot in this form.** Everything below is read from the code and the on-screen texts; the
order of steps is the order the code enforces. Do the first runs with the G1 **hanging from a rig**, with a **safety
person holding the remote** who can put the robot into damping or cut power at any moment.
Prerequisite: [setup.md](setup.md) is done and `quest_launcher.py` is running.
**Run every command on this page from the repository root:** `cd ~/g1-teleop-console/repo` (paths below are relative to it).
`G1TC_PY` must be exported in this shell (setup.md section 1).
**Security:** the pages have no authentication; anyone on the network can start/stop teleop, damp the robot or release ai.
Use a private network only.

## Words you will see

| Word | Meaning |
|---|---|
| ai | Unitree's stock whole-body motion controller (name reported by the MotionSwitcher). While it runs the legs balance |
| debug mode | ai is released; nothing controls the legs. The whole body is limp unless a program or the rig holds it |
| damping / zero torque | Limp states of the robot (FSM 1 / 0). Damping is the emergency stop used here |
| `rt/arm_sdk` / `rt/lowcmd` | The two DDS topics the arms can be commanded on. With ai running: `rt/arm_sdk` (**standing**, `--motion`). Released: `rt/lowcmd` (**hanging**) |
| SAFE / ARMED | Gripper states. SAFE holds the current angle and ignores the trigger. ARMED follows the trigger |
| clutch | The arm follows only while you squeeze the middle finger (grip) button; releasing stops it where it is |
| pass-through | The Quest shows the real room through its cameras (you look at the real robot) |

You can read the current command path any time (no motion):

```bash
$G1TC_PY scripts/teleop/mode_check.py --iface <wired-iface>
# Motion controller: ai | debug | unknown
# Command path: rt/arm_sdk (with --motion) | rt/lowcmd (without --motion)
# Arm motors: enabled | disabled | unknown
```

The arms only move if the **command path matches the state** and the **arm motors are enabled**; otherwise they fail silently.

## A. Standing start (ai keeps the legs; arms only)

The reception page offers this start (and walking, section C). In the Teleop section tick the parts to start: *Arm*, *Gripper*, *Walking*. Valid sets: arm + gripper, arm + gripper + walking, arm only (`--hand none`), arm + walking, gripper only (the standalone `quest_gripper.py`). Walking cannot be chosen without the arm. The hanging start (section B) is **terminal-only**: the page refuses it.
The page also has confirmation-guarded buttons for stopping ai (debug mode) and restoring it; the same warnings as section B apply.

1. **Hang the G1 for the first runs** (do not skip this until you have seen the whole sequence work) and put it in
   **Regular mode** with the remote: L2+B (damping), L2+UP (ready state), R1+X (Regular mode).
   How to get from power-on to damping is in Unitree's G1 manual, not here; do not guess the sequence.
   Why both: the standing start needs ai running (arms are sent on `rt/arm_sdk`, which only works while standing), and the
   code's "standing" check only looks at leg stiffness, so it **cannot tell hanging from standing**. With ai running in the
   rig, ai is trying to balance with the feet off the floor; how it behaves there is **not verified here**. Keep the safety
   person on the remote and put the robot into damping at the first strange leg motion.
   The page checks that ai is running and refuses otherwise.
2. Open `https://<PC IP>:8013` on the Quest. The header shows posture, FSM, ai, motors, teleop and gripper results.
3. **Gripper check (optional but recommended)** in section 2 of the page: *Inspect* first (no motion). Move on only
   if the last line is `OK`. Open/close test, grasp test and calibration are separate buttons and each has its own
   confirmation boxes. Details: `scripts/teleop/gripper_check.py` docstring.
   The page's gripper start is **live only** (the hand moves). `--dry-run` (nothing sent to the hand) and `--fake-hand`
   (no hand server, no DDS) exist only in `quest_gripper.py` run from a terminal; they are for rehearsing the Quest page and
   IPC without any motion (see section E) and do not move the arms.
4. In the teleop section tick **Arm** and **Gripper** (leave *Walking* off), press *Start* and read the confirmation page (standing under ai, clear of the arms,
   a safety person holds the remote). It lists these as text only: nothing is ticked and the server does not check them, so you must make sure of each. The page starts `launch_on_damping.py --motion`, which first checks:
   state watchdog patch applied, IK cache exists, teleop not already running, `rt/lowstate` arriving, ai running and
   the robot standing. Any failure is shown as `Not started: <reason>`; fix it, do not work around it.
5. **Right after startup both arms move slowly to the zero pose** (upstream safe-startup, 2 rad/s). Keep the arms' reach clear.
6. Open the link the page shows (`https://<PC IP>:8012/?ws=wss://<PC IP>:8012`) in the Quest browser. Use
   `?ws=` exactly as shown; without it nothing arrives. Press the **Pass-through** button at the bottom of the screen (not "Virtual Reality", which is opaque).
   Port 8012 only answers after teleop has started (step 4), so before putting the headset on, open `https://<PC IP>:8012` once
   in the Quest browser (not in the headset view) and accept the certificate; the page at 8013 needs the same once.
7. **Arm tracking:** press *Reserve start* in the panel (it checks teleop is waiting and the arm motors are powered; the
   reservation expires after 60 s). In pass-through, align the controllers with the arms, then squeeze the middle
   finger (grip) button; the check is repeated and tracking starts. The terminal alternative is `teleop_cmd.py start --iface <iface>`.
8. **While tracking:** left grip = left arm, right grip = right arm; release to stop where it is. Re-squeezing adds only
   the motion since the squeeze (the arm does not jump). If Quest data stops for 0.3 s it is treated as released.
9. **Gripper:** press **A** on the right controller to toggle SAFE and ARMED; only while ARMED does
   the trigger move the gripper. The page has the same buttons. The hand speed is capped (default 2.0 rad/s; see
   `scripts/teleop/dex1_server/README.md`).
   Other buttons in pass-through: **right A** also toggles the right-arm joint lock, **left X** (short press) toggles the
   left-arm lock, and **left X held 1 s returns the arms to the initial pose (the arms move)**.
10. **Stop:** hold **left Y for 1 s** in pass-through, or press *End teleop* in the Quest panel, or *Stop (return arms, then exit)* on the reception page, or `teleop_cmd.py stop`.
    The arms return to the initial pose first (about 5 s), then the process exits. Do not cut the link meanwhile.
    If it does not exit within 30 s the safety person stops it with the remote or cuts power.

### Emergency

- The safety person puts the robot in **damping** with the remote. The reception page also has a *Damping mode* button.
- Teleop stops sending commands and exits if `rt/lowstate` is stale (the state watchdog patch), and pauses if the Quest data goes stale.
- Software stops are not a safety function. Rely on the remote and the power cut.

## B. Hanging start (ai released; arms on `rt/lowcmd`)

**STOP. Do not run the commands below unless the G1 is hanging in the rig with its feet off the floor, the arms' reach is clear, and a safety person holds the remote.**
Not offered on the page (it refuses); use a terminal. **Releasing ai makes the whole body go limp**: the robot must hang in the rig.
Of `mode_check.py`'s flags only the report and `--print` / `--print-motors` are harmless; `--release` and `--restore`
change the body's state, so the robot must be hanging.

```bash
# 1. release ai (retries internally; whole body goes limp)
$G1TC_PY scripts/teleop/mode_check.py --iface <iface> --release        # "Released (debug state)" or "Already in debug state"
# 2. wait for damping or a stable zero-torque debug state, then launch (waits up to 600 s)
$G1TC_PY scripts/teleop/launch_on_damping.py --iface <iface> --arm G1_29 --xr-dir ~/g1-teleop-console/xr_teleoperate --log ~/teleop.log
```

It launches once the arm motors are enabled (damping from the remote) or once the zero-torque debug state has lasted 2 s.
**The launcher starts immediately and the arms move to the zero pose** (`--allow-zero-torque` is always on in this launcher), so
clear the arms' reach first. Then continue from step 5 of section A. When done, stop teleop first, then restore ai with
`mode_check.py --iface <iface> --restore` (only with teleop stopped; whether the restore behaves correctly is **unverified**). If you are unsure of the robot's
state after a hanging run, leave ai released and power-cycle the robot instead of running `--restore`.

## C. Walking (`--walk`)

Standing mode plus the upstream sticks: left stick = forward/back/sideways (max 0.3 m/s), right stick = turn (max 0.3 rad/s).
The page's start with *Walking* ticked asks for different confirmations (harness removed, 2 m of free flat floor, a safety
person who can damp at once). This is the **least tested** path; do not use it before standing mode works for you.

## D. Standing without the page

```bash
$G1TC_PY scripts/teleop/launch_on_damping.py --iface <iface> --arm G1_29 --xr-dir ~/g1-teleop-console/xr_teleoperate --motion --log ~/teleop.log
```

## E. Rehearsal without moving anything (gripper tool only)

```bash
$G1TC_PY scripts/teleop/quest_gripper.py --hand both --network-interface lo --fake-hand
```

Runs the Quest page, HUD and IPC with a fake hand: no hand server, nothing is published to the robot, the arms are not involved.
Use it to learn the buttons first. It is **not** the arm teleop; the button set differs slightly (see the script docstring).
Not run in the environment where this repository was prepared.

## F. Where things are written

Logs and outputs go to `~/g1-teleop-console/logs/` (`G1TC_LOG_DIR`): `launch_<time>.out`, `quest_gripper_<time>.out`,
`gripper_<test>_<side>_<time>.csv`. The state monitor writes `/tmp/g1tc_g1_state.json`.
