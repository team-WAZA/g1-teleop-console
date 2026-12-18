# Hand debug tool (`dex1-rs485`): move and check a Dex1-1 without teleop

`packages/dex1-rs485` is a small Python tool that talks to a Dex1-1 hand directly through Unitree's expansion box, from a
**laptop (macOS or Linux)**. It needs no Unitree SDK, no DDS, no robot PC and no teleop. With it you can read a hand's state
and open / close it from a browser page.

> **日本語の要約:** `packages/dex1-rs485` は、拡張ボックスの USB シリアルに直接つなぐ Python 製の Dex1-1 ツール(Mac / Linux のノート PC 用。Unitree SDK・DDS・テレオペは不要)。
> ハッカソンでの使い方: ① `dex1 probe --transport box --no-log`(読むだけ)で応答を確認 → ② **`dex1 gui --transport box --skip-preflight`** でブラウザのページを開き、Connect → Open / Close / 角度 + Go。止めるのは STOP か `Esc`。
> **`--skip-preflight` を必ず付ける。** 付けないと「Run preflight」が必要になり、ハンドが自分で閉じて止まった位置をソフト上の 0 にする(ゼロ点合わせにあたる)。運営の指示は「ゼロ点キャリブレーションはしない。角度がおかしければスタッフを呼ぶ」。`--skip-preflight` を付けるとこの 2 つのボタン(Run preflight / Auto zero)はページから消える。`dex1 preflight` と `dex1 console` も同じ理由で使わない。
> 角度は 0.05〜5.2 rad の中で使う(運営が 12/18 に C++ サーバーで確認した範囲)。**`--skip-preflight` の経路はモックでのみ確認、実機では未確認。** 角度や MError がおかしければ STOP を押してスタッフを呼ぶ。
> G1 の PC2 で動かすのは運営が用意した C++ サーバー([scripts/teleop/dex1_server](../scripts/teleop/dex1_server/README.md))。このツールは PC2 用ではない(インストールにインターネットが要る)。

## Quick start for hackathon participants

**1. Install** (laptop with internet; Python 3.11 or newer; `<repo>` is this repository, `<venv>` any directory outside it):

```sh
# macOS
brew install libusb
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "<repo>/packages/dex1-rs485[box]"
```

```sh
# Linux (the box needs WCH's ch343 driver first, see "Install notes")
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "<repo>/packages/dex1-rs485[box]"
```

**2. Check without a hand** (optional, sends nothing to any hardware):

```sh
<venv>/bin/dex1 selftest
<venv>/bin/dex1 probe --transport mock --no-log
```

**3. Read the real hand** (24 V adapter on the box, hands connected; read-only, moves nothing):

```sh
<venv>/bin/dex1 probe --transport box --no-log
```

One hand prints `id=7 OK  q=0.098 rad  temp 33/29 C  24.0 V  MError 0x0  crc A`. With two hands it stops with
"more than one port answered as id 7" and lists the ports: that is expected (both hands are id 7) and shows both answer.

**4. Move the hand** from the browser page:

```sh
<venv>/bin/dex1 gui --transport box --skip-preflight
```

The page opens at `http://127.0.0.1:8765/`. Then:

1. Choose **Hand 1, Hand 2 or Both**, check the port of each hand, press **Connect**.
2. Press **Open** or **Close**, or set an **angle** and press **Go**. Keep the angle within **0.05 to 5.2 rad**.
3. **STOP** (the red button) or `Esc` brakes at once.

Keep fingers clear of the hand and keep a hand on the power.

**Rules:**

- **Always start the GUI with `--skip-preflight`.** With it, the page has no "Run preflight" and no "Auto zero" button. Without it,
  moves stay locked until you run the preflight, and the preflight **closes the hand by itself and sets a software zero**. The
  organizers say: **no zero-point calibration on the Dex1-1.**
- **Do not use `dex1 preflight` or `dex1 console`.** Both run that same closing / zeroing step.
- **If an angle looks wrong** (for example `q` outside about 0 to 5.2 rad, or the page refuses to move because the hand reports an
  angle out of range), or MError is not `0x0`: **press STOP and call staff.** Do not try to fix it with this tool.
- One program per port: stop the hand server and teleop before using this tool on the same box, and close this tool before
  starting them. Ask staff before replugging the box's USB cable from the robot to your laptop.

**What is and is not verified:** the `--skip-preflight` path was checked **only against a simulated hand** (tests, and the page
in a browser), **not on a real hand**. The organizers checked both hands on 12/18 over 0.05 to 5.2 rad **with the C++ server, not
with this tool**. The real-hand moves recorded for this tool (2026-11-20, on a Mac) were all made after a preflight. Start with
a small move (for example Go to 1.0 rad) before a full Open.

## Limits and speeds (read from the code, defaults)

| Item | Value |
|---|---|
| Angle the tool accepts | **-0.2 to 5.2 rad**; a target outside is refused before anything is sent |
| **Recommended at the hackathon** | **0.05 to 5.2 rad**, the range the organizers checked. The tool does not enforce 0.05: do not type less |
| Open / Close buttons | Open goes to **5.1 rad**, Close to **0.1 rad** (both inside the recommended range) |
| GUI speed | slider, **default 1.0 rad/s peak**, 0.1 to 1.5; a full Open from closed takes about 8 s at the default |
| Top speed | **1.5 rad/s peak** (cosine ramp); a faster request is refused, and no move is shorter than 1.0 s |
| `dex1 move` (CLI) | 5.0 s per move by default, made longer when needed to stay under 1.5 rad/s |
| Strength | position gain, default 100 % (`kp_raw` 102), slider 10 to 100 %. Not a torque |
| Start check | a move is refused if the hand reports an angle outside -0.7 to 5.7 rad |
| Automatic brake | tracking error above 0.6 rad, above 60 C, a motor error, or 3 missed replies in a row. Every move ends with a brake |

With `--skip-preflight` no zero offset is set, so every angle is the hand's own angle. These limits are the package's
defaults ([examples/dex1.toml](../packages/dex1-rs485/examples/dex1.toml), [safety.md](../packages/dex1-rs485/docs/safety.md)); this
repository changed none of them. For comparison, the C++ server clamps commands to 0.05 to 5.2 rad and limits speed to 2.0 rad/s.

## What `--skip-preflight` changes, and what the preflight does

Without the flag, the GUI's "Run preflight" (and `dex1 preflight`, and the start of `dex1 console`) does this
(`preflight.py`, `calibrate.py`):

1. Environment check, 10 zero-gain frames (link), and a state check (MError 0, temperature ≤ 50 C, 22 to 26 V). No motion so far.
2. **Auto zero: the hand closes by itself**, slowly (0.4 rad/s, reduced gain), until the position stops changing, and the tool
   **calls that point 0**. It then asks you whether the hand closed fully.
3. A test move to 0.5 rad and back to 0.1 rad.

The zero is a software offset kept in the tool for the session; it is **not written to the hand**. It still drives the finger
against its closed stop to find a zero, which is what the organizers asked participants not to do.

With `--skip-preflight`:

- Open / Close / Go are unlocked as soon as the hand is connected. No zero is set; angles are the hand's own.
- The page **hides and disables "Run preflight" and "Auto zero"** and shows a note instead. This is a change to the page only:
  the driver, the frames sent, the limits and the behaviour without the flag are the same as before.
- Connect sends only zero-gain (idle) frames; Disconnect sends brake frames.

## Two hands and port names

`dex1 gui --transport box` manages both hands in one page. **Both hands answer as motor id 7; the port decides which is which.**
Hand 1 / Hand 2 are numbers in port-name order, not right / left. With **Both**, a move starts only when both hands are
connected. Each hand has a card with port, position, temperature, voltage and MError; the values come from the replies while
the hand is being talked to (nothing polls an idle hand).

| OS | Port names |
|---|---|
| macOS | `/dev/cu.usbmodem*`: two hand channels (USB `1a86:55ec`). A third one ending in `A01` (`1a86:55e7`) is not a hand channel and is never tried. The numbers change with the USB port |
| Linux | `/dev/rcom_ch1`, `/dev/rcom_ch2` (udev names, if your PC has them), or `/dev/ttyCH343USB*` |

To read or move one hand from the command line, name its port (`--box-port` is the serial port; `--port` is the GUI's HTTP port):

```sh
<venv>/bin/dex1 probe --transport box --no-log --box-port /dev/cu.usbmodem11603     # macOS example
<venv>/bin/dex1 probe --transport box --no-log --box-port /dev/ttyCH343USB0         # Linux example
<venv>/bin/dex1 move --to 1.0 --transport box --no-log --box-port <port>            # one move without a preflight, then brake
```

On macOS, which `usbmodem` is CH1 is not verified; plug one hand at a time if you need to know.

## Install notes

- Python **3.11 or newer**; keep the environment outside the repository. Call `<venv>/bin/dex1` by its full path, or
  `source <venv>/bin/activate` first.
- **macOS:** `brew install libusb` is required. The box stays silent on macOS until one USB vendor request is sent; the tool
  sends it through `pyusb` (installed by `[box]` on macOS) and `libusb`. Why: [box.md, "macOS: why pyusb"](../packages/dex1-rs485/docs/box.md#macos-why-pyusb).
- **Linux:** you need permission for the serial port (udev rule or `sudo`). The measurements were made with WCH's `ch343`
  driver (ports `/dev/ttyCH343USB*`, or the udev names `/dev/rcom_ch1` / `rcom_ch2`). With the generic `cdc_acm` driver the same
  box once stopped accepting data after about 1.3 KB, so swap the driver first, as the organizers describe for PC2. This
  repository does not ship the driver.
- **Not for the G1's PC2.** The install downloads packages, and PC2 (192.168.123.164) is offline. An offline install was not
  tried, so none is described. On PC2 use the C++ server the organizers put in `~/hht3_dex1` (after the `ch343` driver swap the
  ports are `/dev/ttyCH343USB0` / `1`).

## Which tool when

| | `packages/dex1-rs485` (this page) | [`scripts/teleop/dex1_server`](../scripts/teleop/dex1_server/README.md) |
|---|---|---|
| What | Python driver, CLI and browser GUI | Modified copy of Unitree's C++ `dex1_1_service` |
| Path to the hand | laptop → USB → box serial port → RS485, frames built in Python | Unitree motor SDK → box serial port; publishes / subscribes **DDS** |
| Runs on | macOS and Linux laptop | **Linux only** (the motor SDK is Linux binaries) |
| Used by teleop | **No.** Standalone | **Yes.** `g1tc_teleop.py`, `gripper_check.py`, `quest_gripper.py` start it |
| Use it when | you want to read or move a hand by itself, without the robot stack | you run teleop, or check the hands on PC2 (`DEX1_PORTS`, `DEX1_DETECT_ONLY=1` detects and exits) |

## What was measured, and what was not

The real-hand records are copied from [packages/dex1-rs485/docs/box.md](../packages/dex1-rs485/docs/box.md), which has the full
text. Nothing was re-measured on hardware for this repository.

Measured on 2026-11-20:

- **Linux (Ubuntu 24.04, `ch343` driver), read-only:** `probe` on `/dev/rcom_ch1` and `/dev/rcom_ch2` gave `id=7 OK`, MError 0x0,
  24.0 to 24.5 V. The GUI connected and showed live state, and refused a move before the preflight. No hand was moved on Linux
  with this tool.
- **Mac, read-only:** before the USB vendor request no hand answered; with it, both ports gave `id=7 OK`.
- **Mac, one hand moved through the GUI's HTTP interface** (a script sent the page's requests; a person watched): preflight
  passed, then open (to 5.081 rad) and close (to 0.121 rad), MError 0x0 throughout.
- **Mac, both hands, the two-hand page in a browser:** the preflight ran one hand after the other and passed on both; Open with
  Both started both hands. The record ends during that move.

Checked in this repository on 2026-12-18, **without hardware** (Python 3.12, macOS):

- The package's tests: 131 passed (129 from the package plus 2 for `--skip-preflight`).
- `dex1 selftest`, `dex1 probe --transport mock`, `dex1 move --to 2.5 --transport mock`.
- `dex1 gui --transport mock --skip-preflight` in a headless browser (one-hand page): the preflight and auto zero controls are
  not shown and do nothing when triggered; Connect, Open (to 5.096 rad) and Close (to 0.104 rad) work; the zero stays unset.
  Without the flag the page is as before (buttons shown, Open locked until the preflight).

**Not verified:**

- **Any move without a preflight on a real hand** (`--skip-preflight`, `dex1 move`).
- The two-hand page with `--skip-preflight` in a browser (the one-hand page was checked; both use the same controls).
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
