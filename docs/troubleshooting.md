# Troubleshooting

Messages below are the ones the code prints (English since v0.1). **Not verified on hardware**: causes are what the code
checks, not field experience. When in doubt, stop, put the robot in damping with the remote, and read the log under `~/g1-teleop-console/logs/`.

**Run every command on this page from the repository root:** `cd ~/g1-teleop-console/repo` (paths below are relative to it).

First look at the command path and motor state (no motion):

```bash
$G1TC_PY scripts/teleop/mode_check.py --iface <iface>
```

| Symptom / message | What the code is telling you | What to check |
|---|---|---|
| Arms do not move, no error | Command path does not match the state, or the arm motors are not enabled | `mode_check.py`: ai running → start with `--motion` (`rt/arm_sdk`); `debug` → hanging start (`rt/lowcmd`). `Arm motors: disabled` → damping from the remote |
| `Not started: ... state-watchdog patch is not applied` | Patches missing in the xr_teleoperate checkout | [setup.md](setup.md) section 3, then `state_watchdog_patch.py --check` |
| `IK cache is missing` | Prebuild not done | [setup.md](setup.md) section 4 |
| `rt/lowstate lost` / `No rt/lowstate for ... s` | No data from the robot on that interface | Wired link, the `--iface` name (`ip -br addr`), that the robot is on and in the same subnet |
| `Someone is sending rt/lowcmd (ai is running)` | Hanging start attempted while ai runs | `mode_check.py --release` (robot must hang), or use the standing start |
| `The stock motion controller (ai) is not running` | Standing start attempted in debug mode | Stand the robot up in Regular mode, or use the hanging start |
| Standing check fails (`launch_on_damping` prints the reason) | Legs not in a standing state | Remote: ready state, then R1+X. Reason text comes from `g1_lowstate.py standing()` |
| `Damping not detected after waiting 600 s` | Arm motors never became enabled and zero-torque never settled | Put the robot in damping with the remote; check `mode_check.py` |
| `teleop or the gripper process is already running` | Old process still alive | `teleop_cmd.py stop` / `quest_gripper_cmd.py stop`; `refused: port ... is in use` has the same cause |
| `Port 8012 is used by another process` | Previous session left something | Stop it; the message names the process |
| Quest cannot open `https://<PC IP>:8012` or `:8013` | Network or certificate | Same network as the PC; `cert.pem`/`key.pem` exist ([setup.md](setup.md) section 2); accept the warning once per port; keep `?ws=wss://<IP>:8012` in the URL |
| Page loads but nothing moves / no data | The `?ws=` part is missing | Use the link the page shows exactly |
| `NG: no gripper detected` (gripper check) | Hand server cannot see the hands | 24 V on the box, USB cables, `/dev/rcom_ch1` / `rcom_ch2` exist ([setup.md](setup.md) USB ports) |
| Gripper detected but moves slowly | Speed is capped | The hand server limit defaults to 2.0 rad/s; see `dex1_server/README.md` |
| Hand server fails to start: serial port busy | Only one process can open the port | Stop teleop, other hand servers, or a running gripper check |
| MError non-zero in `inspect` | Motor fault reported by the hand | Power-cycle the 24 V supply of the box (the check's docstring says `0x8` clears that way) |
| `Paused:` in the teleop log | Both sticks held, or Quest data stopped for 0.3 s | Release the sticks once, then hold both for 0.5 s to resume |
| `Could not release` / MotionSwitcher errors | The RPC is flaky; the tool retries (6–8 times) | Run it again; confirm with `mode_check.py --print` (`debug` / `ai` / `unknown`). The launcher page also suggests trying L2+R2 on the remote |
| Arms did not get all the way home after stop | Upstream prints nothing here; the patch adds a `[go-home-warn]` line | Read the log; the safety person decides about power |

If something is not in this table, it is not known to this repository. Do not guess a fix for a robot that can move; ask Unitree's
documentation or support, and consider opening an issue here with the log excerpt.
