# The official expansion box (`--transport box`)

Unitree's expansion box has two RS485 channels (CH1 right hand, CH2 left hand). Each channel shows up on the computer as a
USB serial port (WCH CH343, USB `1a86:55ec`). The box turns the line around by itself, so the transport is plain serial:
write a frame, read the reply, 6 Mbaud. The box needs its own 24 V AC adapter; without power nothing answers.

## Install (macOS)

The package needs **Python 3.11 or newer**. `uv venv` without `--python` may pick an older one (3.10 failed with
"does not satisfy Python>=3.11" on 2026-11-20), so name the version. The environment lives outside the repository: `<venv>` below is a directory of your choice.

```sh
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "<repo>/packages/dex1-rs485[box]"
brew install libusb                    # macOS: the box needs one USB request before it answers (see "macOS: why pyusb")
<venv>/bin/dex1 --help          # --transport must list: espprog, box, mock
```

Call `<venv>/bin/dex1` by its full path, or run `source <venv>/bin/activate` first; otherwise the shell says
`command not found: dex1`.

## Use

Power the box with its 24 V AC adapter, connect one or both hands, then:

```sh
<venv>/bin/dex1 probe --transport box --no-log   # read-only query on each candidate port; moves nothing
<venv>/bin/dex1 gui --transport box              # web GUI at http://127.0.0.1:<port>/ (opens your browser)
```

The page works in three steps, shown in the bar at the top (the line under it says what to do next, and a locked card says why):

1. **Connect.** Two-hand page: choose the target (Hand 1, Hand 2 or Both) and the port of each hand, then press Connect. One-hand page: press Connect.
2. **Setup.** Press "Run preflight". It checks the environment, the link and the state, then **the hand closes by itself** until the finger stops and a question
   appears, naming the hand and its port: look at that hand and answer whether it closed fully. Then it makes a small test move. With Both, Hand 1 runs first and
   Hand 2 after it, and each hand asks its own question. Moves stay locked until the preflight has passed.
3. **Move.** Open, Close, or an angle with Go; speed and strength sliders. STOP (or `Esc`) brakes (both hands on the two-hand page).

`--no-log` goes after the subcommand. The GUI's preflight and every move after it **move the hand**: keep the fingers clear and a hand on the power.

`--box-port PORT` names the port. The default is `auto` (also `port = "auto"` under `[transport]` in the config). `--port` is the
GUI's HTTP port, not the serial port. For the GUI, `auto` means **two hands** (next section); naming a port with `--box-port` gives the single-hand page.

## The GUI with two hands

`dex1 gui --transport box` (no `--box-port`) opens a page that manages both hands of the box. Both Dex1-1 hands answer as motor id 7, so
the serial port is the only way to tell them apart, and each hand has its own port, chosen in the page.

- **Hand 1 / Hand 2** are numbers, given in the order the ports were found (sorted by port name). The software cannot know which one is
  physically the right or the left hand; the calibration question (which hand just closed?) is what tells you. The Linux names
  `/dev/rcom_ch1` / `rcom_ch2` are only port candidates here, with no right / left meaning attached.
- **Operate: Hand 1 | Hand 2 | Both.** The setup and move buttons act on the chosen target. Each hand has a card (port, state, position,
  temperature, voltage, MError, preflight result); clicking a card chooses it. The page suggests the first free port for each hand; it is a
  suggestion, and the port list can be refreshed. A port in use by the other hand cannot be chosen, and the server refuses it too.
- **Both** rules (checked on the server, not only in the page): a move (open, close, go) starts only if **both** hands are connected and
  have passed the preflight, otherwise nothing is sent to either hand. Connect, preflight, auto zero, status and disconnect run **one hand
  after the other**, and the calibration question is asked once per hand, with the hand's name and port in the dialog. If a hand does not
  reach "done" (for example you answer "no"), the second hand is not started. A new command during such a sequence is refused (busy).
- **Stop** brakes both hands and ends a running sequence.
- **"No, the other hand closed"** in the calibration dialog means the ports are swapped: it sends "no" (the zero is not kept, the preflight
  fails) and writes a warning in the log. Then pick the other port for that hand.
- **Motor error (MError)**: each card shows the last MError (hex; red when not 0) and, while one is non-zero on a connected hand, a banner
  names the hand. Only the meaning of `0x8` is known here (unplug the box's AC adapter, wait 5 seconds, plug it in again; see the
  gripper preflight docs); other codes are shown with "meaning not known here". The values come from the replies the hand sends while
  it is being used; **nothing polls an idle hand**, so a hand that is not being talked to shows its last value.
- **Steps on the page** (both pages): a bar at the top shows 1 Connect, 2 Setup (preflight), 3 Move, with the finished steps marked and the
  step to do now highlighted, and one line says what to do next. A locked card or button says why in a line under it (connect first, preflight
  not passed for which hand, busy with which job, no port chosen). Checked in jsdom against mock servers only; nobody has used it in a browser yet.
- The log has a hand column and a hand filter. Each hand writes its own JSONL log (`gui-hand1-…`, `gui-hand2-…`).

Not tied to the box: any other transport, or `--box-port`, gives the one-hand page as before.

## Port names

| OS | Names | Source |
|---|---|---|
| macOS | `/dev/cu.usbmodem*` (two hand channels, plus `usbmodem*A01` for the other device `55e7`, never a candidate) | measured 2026-11-20 (`11601`, `11603`, `11A01`). The numbers change with the USB port. Which one is CH1: `11603` showed q 0.098 and `11601` q 0.000, like evo-x2 showed for right (CH1) 0.10 and left (CH2) 0.00, so `11603` is probably CH1 (right): **inferred, not proven** |
| Linux | `/dev/rcom_ch1` (right, CH1), `/dev/rcom_ch2` (left, CH2), or `/dev/ttyCH343USB*` | measured on evo-x2 (Ubuntu 24.04) |

The box also shows a second USB device, `1a86:55e7` (UART + SPI + I2C + JTAG). It is not a hand channel and is never
a candidate.

## macOS: why pyusb

On macOS the box's `1a86:55ec` binds to Apple's generic CDC driver. That driver never sends the vendor request that WCH's Linux
driver (`ch343.c`, chip type CH346C mode 2) sends when a port is opened: `bmRequestType 0x40, bRequest 0xC1, wValue 0x01 | port << 8`
(and `0x02 | port << 8` on close). Without it the two ports stay silent and stop taking data after a few KB (the 2026-11-05 records in
`rcom-exp-box-spec.md`, a file of the repository this package was copied from, not included here). `BoxTransport` sends the "open" request for both ports through pyusb and
libusb before it opens the serial ports (`box.enable_ports()`, macOS only; it needs no root). It stays in effect until the
box is replugged, so repeating it is harmless. The request is copied from WCH's driver source, not from a Unitree or WCH document for this box.

Replacing the Mac's WCH driver instead did not work (see below), and is not needed.

## Auto-detect

With `auto`, every candidate port is sent the read-only state query for the configured motor id (default 7). The one port that
answers is used. **None or several is an error**, not a guess: both Dex1-1 hands currently answer as id 7, so with two hands
connected you must name the port with `--box-port`. On macOS the port number does not tell you which channel is which: plug
one hand at a time, or try each port. Which `usbmodem` is CH1 is **unverified**.

Each port is opened exclusively, so a second program (or a second GUI) on the same port fails at once instead of sharing the line.
The first queries after opening a port were once lost on evo-x2, so the probe tries up to 5 times per port and the connection sends
3 idle frames (they move nothing) before the first real exchange. The cause of the lost queries is unknown and these two
measures are not proven to fix it.

## What was measured, and what was not

Measured on 2026-11-20 on **evo-x2 (Linux)**, one right hand (and a left hand on the other channel), read-only, the hand was not moved:

- `dex1 probe --transport box --box-port /dev/rcom_ch1` and `/dev/rcom_ch2`: `id=7 OK`, first byte about 1.7 ms, MError 0x0, 24.0-24.5 V.
- `dex1 gui --transport box` over HTTP: connected ("via /dev/rcom_ch2"), live state shown, a move before the preflight refused, disconnect OK.
- 48 of 48 replies in the reply-sequence test; auto-detect with both hands connected reported "more than one port answered" as designed.
- After the Mac's "no answer", the same box and hands on evo-x2 with the official `gripper_preflight.sh` (both hands): motor detection found right (CH1) and left (CH2), states q 0.10 / 0.00, 29 / 28 C, MError 0x0 on both. So the box and both hands answer on Linux; the silence is specific to the Mac. (The run was stopped at the calibration question; no motion is recorded here.)
- Automated tests with a fake serial port in front of the mock hand (`tests/test_box.py`), including the GUI preflight.

Measured on 2026-11-20 on **a Mac** with the box connected (read-only, nothing moved):

- The box shows as `/dev/cu.usbmodem11601` and `11603` (USB `1a86:55ec`, "USB Dual_Serial", the two hand channels) and `/dev/cu.usbmodem11A01` (`1a86:55e7`). The candidate filter picks the first two and leaves out `11A01`.
- pyserial opened both ports at 6000000 baud without an error.
- The install above (Python 3.12, `[box]`) worked on this Mac.
- **Before the fix, no hand answered**: `dex1 probe --transport box` ended with "no hand answered as id 7", and 10 raw queries per port returned 0 bytes, with the same box, power and hands that answered on evo-x2.
- **After the vendor "open" request** (sent once with `libusb`, a script outside the package), both ports returned id 7, and `dex1 probe --transport box --box-port` gave `id=7 OK`, 24.0-24.5 V, MError 0x0. So macOS runs these ports at 6 Mbaud once they are opened.
- **With the code in the package** (`enable_ports()`, after replugging the box): `dex1 probe --transport box` with `auto` stopped with "more than one port answered as id 7: usbmodem11601, usbmodem11603" (both hands connected, as designed), and each port named with `--box-port` gave `id=7 OK` (`11601`: q 0.000, 32/28 C; `11603`: q 0.098, 33/29 C).

Measured on 2026-11-20 on **a Mac, a real hand moved through the GUI's HTTP interface** (the same requests the page sends; no browser was driven; `dex1 gui --transport box --box-port /dev/cu.usbmodem11603`, hand free to move, a person watching):

- Connect (id 7, "via /dev/cu.usbmodem11603"), then the preflight: environment PASS, link PASS (10/10 replies, median first byte 2.0 ms), state PASS (MError 0x0, 33/29 C, 24.0 V).
- Auto zero closed the finger by itself (from q 0.098, travelled 0.233 rad); the person confirmed by eye that the fingers were fully closed; calibration PASS (closed reads 0.001 rad). Then the 0.5 rad test move PASS (peak 0.474 rad, back to 0.121 rad), "preflight OK".
- Open (0.121 to 5.081 rad, 5.2 s) and close (back to 0.121 rad, 5.2 s) from the GUI's buttons' requests, MError 0x0 and 24.0-24.5 V throughout. That the fingers reached the full open position was read from q, not looked at.
- A move before the preflight (and before connecting) was refused, as designed.
- The script's `disconnect` request came while the brake was still running and was refused ("busy with brake"); stopping the GUI process released the port. Not a package fault we know of, but the disconnect button right after Stop was not tried by hand.
- The port `11603` was the one named; the hand behind it is **assumed** to be the right hand (CH1) because its q at rest was 0.098; nobody checked which hand it was.

Mac driver (read-only `ioreg` / `systemextensionsctl`, 2026-11-20):

- The box's `1a86:55ec` is bound to Apple's generic CDC driver (`AppleUSBACMControl`). WCH's `cn.wch.CH34xVCPDriver` driver extension is installed and enabled on this Mac, but it is **not** the driver that bound this device.
- On 2026-11-05 the same box on a Mac and on the G1 with the generic `cdc_acm` driver stopped accepting data after about 1.3 KB, and the WCH `ch343` driver fixed it on Linux (`rcom-exp-box-spec.md`, a record in the repository this package was copied from; it is not included here). So the generic driver is the **leading suspect** for the silence above. It is a suspicion: this has not been shown to be the cause of the missing answer.
- Whether any WCH macOS driver supports `55ec` is **unconfirmed**. WCH's package (`ch34xser_macos`) lists CH346 as supported, but nobody has installed it for this box.

Replacing the Mac's WCH driver (2026-11-20, attempted, **did not work**):

- WCH's current package (`ch34xser_macos`, V2.1) lists `0x55ec` and `0x55e7`; the one installed on this Mac did not. Its driver extension still reports version `1.0/1`, the same as the installed one.
- Installing the package and pressing "Install" in `CH34xVCPDriver.app` showed a success pop-up, but `systemextensionsctl list` kept the old extension and the box stayed on the generic CDC driver (`usbmodem*`). Moving the app to the Trash, emptying it and rebooting did not remove the old extension either.
- `systemextensionsctl uninstall` refuses while System Integrity Protection is on. Turning SIP off was not tried and is not recommended.
- So on this Mac the box is still driven by Apple's generic driver, and it works with the vendor request above. Whether WCH's driver would also work was **not** found out.

Measured on 2026-11-20 on **a Mac, both hands, the two-hand page in a browser** (`dex1 gui --transport box`; the user ran it and pasted the page text and log; hands free to move). Read from that paste:

- Connect (Both): Hand 1 on `/dev/cu.usbmodem11601`, Hand 2 on `/dev/cu.usbmodem11603`, both "connected: id 7" within 0.2 s of each other.
- The preflight with Both ran **one hand after the other** (Hand 1 13:42:13.8 to 13:42:26.2, then Hand 2 to 13:42:38.5) and **passed on both**:
  - Hand 1: link 10/10 (median first byte 2.0 ms), state MError 0x0, 33/28 C, 24.0 V; auto zero from q 0.017 to a stop at q -0.108 (offset -0.107 rad); calibration reading 0.000 rad (travel 0.124 rad); test move peak 0.469 rad, back to 0.141 rad.
  - Hand 2: link 10/10 (2.0 ms), MError 0x0, 34/29 C, 24.0 V; auto zero from q -0.021 (offset -0.135 rad); calibration reading 0.001 rad (travel 0.114 rad); test move peak 0.474 rad, back to 0.123 rad.
- After both passed, "Open" with Both started both hands at once (7.8 s each, from 0.141 and 0.123 rad to 5.100 rad). The page text was copied while they moved (q 4.284 and 4.285 rad, MError 0x0 on both, 24.0 and 24.5 V). **The paste ends there: how the move ended, and Close, are not recorded.** A screenshot taken afterwards (below) shows q 5.083 and 5.070 rad, near the 5.100 target, with the page at step 3; it does not show that the hands had stopped.
- The page showed the three steps, the mid-move lock line ("locked while open runs") and one card per hand.
- **Calibration question:** the person who ran it says (asked afterwards, 2026-11-20) they **looked at the hand** before answering. The log has the answer about 1.2 s after the closing stopped but not its content, so this rests on that statement. Which hand (right or left) sits on which port was not recorded, and it does not need to be: it differs from one setup to the next (the user, 2026-11-20), and the calibration question tells you each time.


![The two-hand page after both preflights passed and Open was pressed with Both: Hand 1 q 5.083 rad, Hand 2 q 5.070 rad, MError 0x0 on both. Cropped; the log pane is cut off.](images/gui-two-hands-open.png)

Two-hand GUI, checked **without hardware** on 2026-11-20 (mock hands behind the box transport, real HTTP): 14 new tests (`tests/test_gui_hands.py`;
the whole suite is 122 passed) cover port choice per hand and the refusal of one port for two hands, "Both" refusing a move until both hands are
ready, sequential connect / preflight with one question per hand, Stop ending a both-preflight before the second hand starts, and events
naming their hand. The page's script was also run in jsdom against a mock two-hand server (suggested ports, connect both, two questions naming
Hand 1 and Hand 2, open, the MError banner, the hand filter, the Japanese labels) and against the single-hand server. (The real-hand run above came after these checks; it was the user's, not run by Claude.)

**Not verified:**

- How the two-hand Open ended, Close, the slider and Go with two hands, and Stop with two hands moving, on real hardware.
- The motor-error banner on a real error (it was checked only with a made-up MError 0x8 reply).
- The one-hand page on a real hand after this change (only mock hands).
- macOS: which `usbmodem` is CH1 (inferred only), and whether the port numbers stay the same after a replug.
- Two GUI requests choosing the same port at once (pyserial's exclusive open should refuse the second; not tested).
- Behavior when `libusb` / `pyusb` are missing.
- Open / close pressed by a person in the browser page on the Mac with the box (the requests were sent by a script).
- The preflight, auto zero and open / close on the other hand (`usbmodem11601`, assumed left / CH2).
- The cause of the lost first queries.
- Calibration is not written to the hand (session only), so the "calibrated, only one change per power-up" refusal of the official tool does not apply here.
