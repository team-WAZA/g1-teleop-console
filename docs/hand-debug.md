# Hand debug tool (`dex1-rs485`): check a Dex1-1 without teleop

`packages/dex1-rs485` is a small Python tool that talks to a Dex1-1 hand directly through Unitree's expansion box, from a
**laptop (macOS or Linux)**. It needs no Unitree SDK, no DDS, no robot PC and no teleop. Use it to answer one question quickly:
"does this hand answer, and what does it report?"

> **日本語の要約:** `packages/dex1-rs485` は、拡張ボックスの USB シリアルに直接つなぐ Python 製の Dex1-1 点検ツール(Mac / Linux のノート PC 用。Unitree SDK・DDS・テレオペは不要)。
> **ハッカソンでは、まず `dex1 probe --transport box`(読むだけ、動かない)を使う。**
> GUI の「Run preflight」は**押さない**: ハンドが自分で閉じて止まった位置を 0 とみなす(ゼロ点合わせにあたる動作。値はハンドに書き込まず、そのセッションだけ)。運営の指示は「Dex1-1 のゼロ点キャリブレーションはしない。角度がおかしければスタッフを呼ぶ」。
> preflight なしで動かす道は `dex1 gui --transport box --skip-preflight` と `dex1 move --to <rad>` の 2 つあるが、**実機では未確認**(モックのみ)。動かす前にスタッフに確認すること。
> G1 の PC2 で動かすのは運営が用意した C++ サーバー([scripts/teleop/dex1_server](../scripts/teleop/dex1_server/README.md))。このツールは PC2 用ではない(インストールにインターネットが要る)。

## Hackathon rules first (2026-12-19)

The organizers' instructions, and what they mean for this tool:

| Organizers say | With this tool |
|---|---|
| **Do not run zero-point calibration on the Dex1-1.** If the angles look wrong, call staff. | **Do not press "Run preflight" or "Auto zero" in the GUI, and do not run `dex1 preflight` or `dex1 console`** (without `--skip-preflight`). They close the hand until it stops and take that point as zero (details below). Use `dex1 probe` instead; it only reads. |
| Both hands were checked by the organizers on 12/18: 0.05 to 5.2 rad, open / close fine. | You do not need this tool to "fix" a hand. If `probe` shows an angle outside about 0 to 5.2 rad, or MError other than `0x0`, **stop and call staff.** |
| On the G1's PC2 (192.168.123.164, offline) the USB serial driver must be swapped to `ch343` first (the ports become `/dev/ttyCH343USB0` / `1`). The built server and the driver are in `~/hht3_dex1` on PC2. | That is the path for teleop: the C++ server, [scripts/teleop/dex1_server](../scripts/teleop/dex1_server/README.md) (`DEX1_PORTS`, `DEX1_DETECT_ONLY=1`). **This Python tool is for a laptop, not for PC2**: its install downloads packages from the internet, and PC2 is offline. An offline install on PC2 was not tried, so none is described here. |

## Which tool when

| | `packages/dex1-rs485` (this page) | [`scripts/teleop/dex1_server`](../scripts/teleop/dex1_server/README.md) |
|---|---|---|
| What | Python driver, CLI and browser GUI | Modified copy of Unitree's C++ `dex1_1_service` |
| Path to the hand | laptop → USB → box serial port → RS485, frames built in Python | Unitree motor SDK → box serial port; publishes / subscribes **DDS** |
| Runs on | macOS and Linux laptop | **Linux only** (the motor SDK is Linux binaries) |
| Used by teleop | **No.** Standalone | **Yes.** `g1tc_teleop.py`, `gripper_check.py`, `quest_gripper.py` start it |
| Use it when | you want to see if a hand answers and read its state without the robot stack | you run teleop, or check the hands on PC2 (`DEX1_DETECT_ONLY=1` detects and exits) |

**One program per port.** A box serial port is opened exclusively. Stop the hand server (and teleop) before using this tool on
the same box, and close this tool before starting them. To use a laptop, the box's USB cable has to go to the laptop instead of
PC2: ask staff before replugging anything on the robot.

## Install (laptop, needs internet)

Python **3.11 or newer**. Put the environment outside the repository (`<venv>` is a directory of your choice, `<repo>` this
repository).

```sh
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "<repo>/packages/dex1-rs485[box]"
<venv>/bin/dex1 --help          # --transport must list: espprog, box, mock
```

- **macOS:** also `brew install libusb`. The box stays silent on macOS until one USB vendor request is sent; the tool sends it
  through `pyusb` (installed by `[box]` on macOS) and `libusb`. Why: [box.md, "macOS: why pyusb"](../packages/dex1-rs485/docs/box.md#macos-why-pyusb).
- **Linux:** you need permission for the serial port (udev rule or `sudo`). The measurements were made with WCH's `ch343`
  driver (ports `/dev/ttyCH343USB*`, or the udev names `/dev/rcom_ch1` / `rcom_ch2`). With the generic `cdc_acm` driver the same
  box once stopped accepting data after about 1.3 KB, so swap the driver first, as the organizers describe for PC2. This
  repository does not ship the driver.

Call `<venv>/bin/dex1` by its full path, or `source <venv>/bin/activate` first.

## Try it without a hand

```sh
<venv>/bin/dex1 selftest                           # frame check against vendor SDK frames; sends nothing
<venv>/bin/dex1 probe --transport mock --no-log    # a simulated hand: id=7 OK  q=...  temp ...  MError 0x0
<venv>/bin/dex1 gui --transport mock               # the GUI with a simulated hand
```

## Step 1: `probe` (read-only; this is the one to use)

Power the box with its 24 V AC adapter, connect the hand(s), then:

```sh
<venv>/bin/dex1 probe --transport box --no-log
```

It sends a read-only state query to each candidate port and **moves nothing**. A hand that answers prints one line:

```
id=7 OK  q=0.098 rad  temp 33/29 C  24.0 V  MError 0x0  crc A
```

- `q` is the hand's own angle in rad (no zero offset applied), then case / coil temperature, supply voltage and the motor error.
- **Both hands answer as motor id 7**, so with two hands connected `probe` stops with "more than one port answered as id 7"
  and lists the ports. That message already proves both hands answer. To read each one, name its port:

```sh
<venv>/bin/dex1 probe --transport box --no-log --box-port /dev/cu.usbmodem11603     # macOS example
<venv>/bin/dex1 probe --transport box --no-log --box-port /dev/ttyCH343USB0         # Linux example
```

`--box-port` is the serial port. (`--port` on `dex1 gui` is the GUI's HTTP port, a different thing.)

### Port names

| OS | Names |
|---|---|
| macOS | `/dev/cu.usbmodem*`: two hand channels (USB `1a86:55ec`). A third one ending in `A01` (`1a86:55e7`) is not a hand channel and is never tried. The numbers change with the USB port |
| Linux | `/dev/rcom_ch1`, `/dev/rcom_ch2` (udev names, if your PC has them), or `/dev/ttyCH343USB*` |

The software cannot tell the right hand from the left: **the port decides, not the id.** On macOS, which `usbmodem` is CH1 is
not verified; plug one hand at a time if you need to know.

## Step 2: the GUI (`dex1 gui --transport box`): read this before you press anything

```sh
<venv>/bin/dex1 gui --transport box        # http://127.0.0.1:8765/ opens in your browser; loopback only
```

With the box, the page manages **two hands**: choose **Hand 1, Hand 2 or Both** and a port for each, then Connect. Hand 1 / 2
are just numbers in port-name order, not right / left. Each hand has a card with port, state, position, temperature, voltage
and MError. Connecting sends only zero-gain (idle) frames, no position command; Disconnect sends brake frames. The values come from the replies while the
hand is being talked to; nothing polls an idle hand.

**What "Run preflight" does** (read from `preflight.py` and `calibrate.py`):

1. Environment check, 10 zero-gain frames (link), and a state check (MError 0, temperature ≤ 50 C, 22 to 26 V). No motion so far.
2. **Auto zero: the hand closes by itself**, slowly (0.4 rad/s, reduced gain), until the position stops changing, and the tool
   **calls that point 0**. It then asks you whether the hand closed fully.
3. A test move to 0.5 rad and back to 0.1 rad.

The zero is a software offset kept in this tool for the session only. **It is not written to the hand**, and it is gone when
you disconnect. Even so, it drives the finger against its closed stop to find a zero, which is what the organizers asked
participants not to do. **At the hackathon, do not run it.** The same applies to the "Auto zero" button, `dex1 preflight`, and
`dex1 console` (it starts with the preflight).

Without a passed preflight the Open / Close / Go buttons stay locked, so the default GUI at the hackathon is a
**connect-and-read page**. That is enough to see position, temperature, voltage and MError of both hands.

### Moving a hand without the preflight (exists; **not verified on a real hand**)

Two paths in the tool move a hand without the closing / zeroing step. They use the hand's own angle as it is:

```sh
<venv>/bin/dex1 gui --transport box --skip-preflight                               # unlocks Open / Close / Go without a preflight
<venv>/bin/dex1 move --to 2.5 --transport box --box-port <port> --no-log           # one move to an absolute angle [rad], then brake
```

- **Ask staff before moving a hand with this tool.** For moving the hands at the event, the organizers' path is the C++ server
  and teleop.
- Checked only against the simulated hand (`--transport mock`) on 2026-12-18. **Nobody has run either path on a real hand
  through the box.** All recorded real-hand moves were made after a preflight.
- With `--skip-preflight` the "Run preflight" and "Auto zero" buttons are still on the page. Do not press them.
- Limits that still apply: targets outside -0.2 to 5.2 rad are refused; Open goes to 5.1 rad and Close to 0.1 rad; peak speed
  1.5 rad/s; a move is refused if the hand's reported angle is out of range at the start; a tracking error above 0.6 rad,
  over 60 C, MError or 3 missed replies brake the hand. Every move ends with a brake. STOP or `Esc` brakes.
- The hand is a strong actuator. Keep fingers clear and a hand on the power. See [safety.md](../packages/dex1-rs485/docs/safety.md).

## What was measured, and what was not

Copied from [packages/dex1-rs485/docs/box.md](../packages/dex1-rs485/docs/box.md), which has the full records. Nothing here was
re-measured for this repository.

Measured on 2026-11-20:

- **Linux (Ubuntu 24.04, `ch343` driver), read-only:** `probe` on `/dev/rcom_ch1` and `/dev/rcom_ch2` gave `id=7 OK`, MError 0x0,
  24.0 to 24.5 V. The GUI connected and showed live state, and refused a move before the preflight. No hand was moved on Linux
  with this tool.
- **Mac, read-only:** before the USB vendor request no hand answered; with it, both ports gave `id=7 OK`.
- **Mac, one hand moved through the GUI's HTTP interface** (a script sent the page's requests; a person watched): preflight
  passed, then open (to 5.081 rad) and close (to 0.121 rad), MError 0x0 throughout.
- **Mac, both hands, the two-hand page in a browser:** the preflight ran one hand after the other and passed on both; Open with
  Both started both hands. The record ends during that move.

Checked in this repository on 2026-12-18, **without hardware**: the package's tests (129 passed, Python 3.12, macOS),
`dex1 selftest`, `dex1 probe --transport mock`, and the two no-preflight paths above against the simulated hand.

**Not verified:**

- Any move without a preflight on a real hand (`--skip-preflight`, `dex1 move`).
- How the two-hand Open ended, and Close, the slider, Go and Stop with two hands moving, on real hardware.
- Any motion on Linux with this tool; the tool on the G1's PC2; an offline install.
- macOS: which `usbmodem` is CH1, and whether the port numbers stay the same after a replug.
- The motor-error banner on a real error; behavior when `libusb` / `pyusb` are missing.
- Long or repeated runs (thermal). The default limits come from one hand.

## More

- [packages/dex1-rs485/README.md](../packages/dex1-rs485/README.md): all commands and options
- [packages/dex1-rs485/docs/box.md](../packages/dex1-rs485/docs/box.md): the box transport, port detection, the full measurement records
- [packages/dex1-rs485/docs/safety.md](../packages/dex1-rs485/docs/safety.md): limits
- [scripts/teleop/dex1_server/README.md](../scripts/teleop/dex1_server/README.md): the C++ hand server used by teleop
- Unitree's guide: [Dex1-1 SDK Tutorial](https://support.unitree.com/home/en/dex1-1_gripper/dex1_1)

`packages/dex1-rs485` is Apache-2.0 with its own [LICENSE](../packages/dex1-rs485/LICENSE) and
[NOTICE](../packages/dex1-rs485/NOTICE) (the frame layout follows Unitree's public SDK, BSD-3-Clause). It is not affiliated with Unitree.
