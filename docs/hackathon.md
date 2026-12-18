# Hackathon 2026-12-19: moving a Dex1-1 with the hand debug tool

**This page applies only to the hackathon on 2026-12-19. It can be deleted afterwards.** The general guide to the tool is
[hand-debug.md](hand-debug.md); this page only adds the rules of the event.

> **日本語の要約(2026-12-19 のハッカソン専用。終わったら消してよい):**
> ① `dex1 probe --transport box --no-log`(読むだけ)で応答を確認 → ② **`dex1 gui --transport box --skip-preflight`** でブラウザのページを開き、Connect → Open / Close / 角度 + Go。止めるのは STOP か `Esc`。
> **`--skip-preflight` を必ず付ける。** 付けないと「Run preflight」が必要になり、ハンドが自分で閉じて止まった位置をソフト上の 0 にする(ゼロ点合わせにあたる)。運営の指示は「ゼロ点キャリブレーションはしない。角度がおかしければスタッフを呼ぶ」。同じ理由で `dex1 preflight` と `dex1 console` は使わない。
> 角度は 0.05〜5.2 rad の中で使う(運営が 12/18 に両ハンドを点検し、この範囲の開閉に問題なしとした。使ったソフトは書かれていない)。**`--skip-preflight` の経路はモック(模擬ハンド)でのみ確認、実機では未確認。** 角度や MError がおかしければ STOP を押してスタッフを呼ぶ。
> このツールはノート PC 用。G1 の PC2 では運営が用意した C++ サーバー([scripts/teleop/dex1_server](../scripts/teleop/dex1_server/README.md))を使う(PC2 はオフラインで、オフラインでのインストールは未確認)。

## Quick start

**1. Install** on your laptop (needs internet; Python 3.11 or newer; `<repo>` is this repository, `<venv>` any directory outside it):

```sh
# macOS
brew install libusb
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "<repo>/packages/dex1-rs485[box]"
```

```sh
# Linux (the box needs WCH's ch343 driver first, see hand-debug.md "Install notes")
uv venv --python 3.12 <venv>
uv pip install -p <venv> -e "<repo>/packages/dex1-rs485[box]"
```

**2. Read the real hand** (24 V adapter on the box, hands connected; read-only, moves nothing):

```sh
<venv>/bin/dex1 probe --transport box --no-log
```

One hand prints `id=7 OK  q=0.098 rad  temp 33/29 C  24.0 V  MError 0x0  crc A`. With two hands it stops with
"more than one port answered as id 7" and lists the ports: that is expected (both hands are id 7) and shows both answer.

**3. Move the hand** from the browser page:

```sh
<venv>/bin/dex1 gui --transport box --skip-preflight
```

The page opens at `http://127.0.0.1:8765/`. Then:

1. Choose **Hand 1, Hand 2 or Both**, check the port of each hand, press **Connect**.
2. Press **Open** or **Close**, or set an **angle** and press **Go**. Keep the angle within **0.05 to 5.2 rad**.
3. **STOP** (the red button) or `Esc` brakes at once.

Keep fingers clear of the hand. Start with a small move (for example Go to 1.0 rad) before a full Open.

## Rules at the event

- **Always start the GUI with `--skip-preflight`.** The organizers say: **no zero-point calibration on the Dex1-1; if an angle
  looks wrong, call staff.** Without the flag, moves stay locked until you run the preflight, and the preflight closes the hand
  by itself and sets a software zero. With the flag the page has no "Run preflight" and no "Auto zero" button, and angles are
  the hand's own.
- **Do not use `dex1 preflight` or `dex1 console`.** Both run that same closing / zeroing step.
- **Stay within 0.05 to 5.2 rad.** The organizers inspected both hands on 12/18 (software used not stated) and found open / close
  in 0.05 to 5.2 rad normal. This tool's `--skip-preflight` path itself was not run on a real hand. The tool itself accepts -0.2 to 5.2 rad and does not enforce 0.05: do not type less. The Open and Close
  buttons go to 5.1 and 0.1 rad, inside the range.
- **If an angle looks wrong** (for example `q` outside about 0 to 5.2 rad, or the page refuses to move because the hand reports an
  angle out of range), or MError is not `0x0`: **press STOP and call staff.** Do not try to fix it with this tool.
- One program per port: stop the hand server and teleop before using this tool on the same box, and close this tool before
  starting them. Ask staff before replugging the box's USB cable from the robot to your laptop.

## What is and is not verified

- The `--skip-preflight` path was checked **on the simulated hand only** (tests, and the page in a browser), **not on a real hand**.
- The real-hand moves recorded for this tool (2026-11-20, on a Mac) were all made after a preflight.
- **Laptop only.** The tool was not run on the G1's PC2. Its install downloads packages and PC2 (192.168.123.164) is offline;
  an offline install was not verified, so none is described.

Limits, speeds and the full list of what was measured: [hand-debug.md](hand-debug.md).

## This tool and the organizers' hand server

The organizers' guide points to the C++ hand server, which is the path teleop uses. On PC2 use the server the organizers built
in `~/hht3_dex1` (after the `ch343` driver swap the ports are `/dev/ttyCH343USB0` / `1`). This repository's copy and its notes
are in [scripts/teleop/dex1_server](../scripts/teleop/dex1_server/README.md).

| | `packages/dex1-rs485` (this page) | C++ hand server |
|---|---|---|
| Runs on | your laptop, macOS or Linux | Linux only; PC2 |
| Talks to the hand | directly over the box's USB serial ports | Unitree motor SDK, then DDS |
| Used by teleop | no | yes |
| Use it when | you want to read or move a hand by itself | you run teleop, or check the hands on PC2 |
