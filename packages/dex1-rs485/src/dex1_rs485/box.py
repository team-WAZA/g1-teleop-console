"""Transport for Unitree's official expansion box: one CH343 USB-serial port per RS485 channel, 6 Mbaud.

The box turns the line around by itself, so this is plain serial: write the frame, read the reply. No driver is bundled.
Port names: macOS `/dev/cu.usbmodem*` (USB 1a86:55ec, from the 2026-11-04 record), Linux `/dev/rcom_ch1|2` (udev names you
create yourself; no rule is bundled) or `/dev/ttyCH343USB*`.

With port "auto" every candidate port is asked for the motor's state (a read-only query, it moves nothing). Exactly one
answer is used; none or several is an error, because two hands that both answer as id 7 must not be mixed up.
"""
from __future__ import annotations

import glob
import os
import sys
import time
from collections.abc import Callable

from .config import TransportConfig
from .i18n import t
from .protocol import build_query, find_reply
from .transport import Exchange, Transport

BOX_VID, BOX_PIDS = 0x1A86, (0x55EC,)  # WCH CH343 "USB Dual_Serial"; 55e7 (UART+SPI+I2C+JTAG) is another device
LINUX_NAMED = "/dev/rcom_ch*"  # fixed names for CH1 (right) and CH2 (left)
LINUX_RAW = "/dev/ttyCH343USB*"
PORT_AUTO = "auto"
PROBE_TRIES = 5  # on a Linux PC (Ubuntu 24.04, 2026-11-20) the first 2-3 queries after a cold open were once lost; later opens answered 40/40
REOPEN_SETTLE_S = 0.2  # a port closed and opened again at once once raised 'readiness to read but no data' (cause unknown)
WARMUP_EXCHANGES = 3  # idle frames sent and dropped after opening; they move nothing
VENDOR_OPEN_REQUEST = 0xC1  # WCH ch343 driver (CHIP_CH346C_M2): vendor request sent when a port is opened, value 0x01 | port << 8
VENDOR_OPEN_VALUE = 0x01  # the same request with 0x02 closes it; the driver sends it on close
VENDOR_REQUEST_TYPE = 0x40  # host to device, vendor, device
VENDOR_PORTS = 2  # the 55ec has two UART ports
VENDOR_TIMEOUT_MS = 1000
POLL_S = 0.0005
WRITE_TIMEOUT_S = 0.5


def _needs_vendor_open() -> bool:
    """macOS binds the box to Apple's generic CDC driver, which never sends WCH's 'open port' request (see enable_ports)."""
    return sys.platform == "darwin"


def enable_ports() -> None:
    """Send WCH's vendor 'open port' request to both UARTs of every box (macOS only, a control transfer, nothing moves).

    Without it the box's two ports stay silent on macOS (measured 2026-11-20: 0 bytes of 10 queries; after it both
    hands answered). The request is the one WCH's Linux driver sends on open (driver/ch343.c); it stays in effect
    until the box is power-cycled or replugged, so repeating it is harmless. Needs pyusb and libusb (brew install libusb).
    """
    if not _needs_vendor_open():
        return
    try:
        import usb.core
    except ImportError as e:
        raise RuntimeError(t("box_vendor_missing")) from e
    try:
        devices = list(usb.core.find(find_all=True, idVendor=BOX_VID, idProduct=BOX_PIDS[0]) or [])
        if not devices:
            raise RuntimeError(t("box_vendor_nodev"))
        for dev in devices:  # which device owns the chosen port is not known here; the request is harmless for the others
            for port in range(VENDOR_PORTS):
                dev.ctrl_transfer(VENDOR_REQUEST_TYPE, VENDOR_OPEN_REQUEST, VENDOR_OPEN_VALUE | (port << 8), 0, None, VENDOR_TIMEOUT_MS)
    except (usb.core.USBError, ValueError) as e:  # NoBackendError (no libusb) is a USBError
        raise RuntimeError(t("box_vendor_failed", err=e)) from e


def _open_serial(port: str, baud: int):
    """Open one port for exclusive use (a second program, or a second GUI, fails fast instead of sharing the line)."""
    try:
        import serial
    except ImportError as e:
        raise RuntimeError(t("box_pyserial_missing")) from e
    return serial.Serial(port, baud, timeout=0, write_timeout=WRITE_TIMEOUT_S, exclusive=True)


def candidate_ports() -> list[str]:
    """Serial ports that may be a box channel, in a stable order."""
    named = sorted(glob.glob(LINUX_NAMED))
    if named:
        return named
    found = sorted(glob.glob(LINUX_RAW))
    try:
        from serial.tools import list_ports
        found += sorted(p.device for p in list_ports.comports() if p.vid == BOX_VID and p.pid in BOX_PIDS)
    except ImportError:
        pass
    seen: set[str] = set()
    return [p for p in found if not (os.path.realpath(p) in seen or seen.add(os.path.realpath(p)))]


def _answers(ser, motor_id: int, wait_s: float) -> bool:
    query = build_query(motor_id)
    for _ in range(PROBE_TRIES):
        ser.reset_input_buffer()
        ser.write(query)
        ser.flush()
        buf, end = b"", time.monotonic() + wait_s
        while time.monotonic() < end:
            buf += ser.read(4096)
            reply, _ = find_reply(buf)
            if reply is not None:
                return reply.motor_id == motor_id
            time.sleep(POLL_S)
    return False


def find_box_port(motor_id: int, baud: int, wait_s: float) -> str:
    """The one candidate port whose hand answers as motor_id; RuntimeError when there is none or more than one."""
    ports = candidate_ports()
    if not ports:
        raise RuntimeError(t("box_no_ports"))
    answering, failed = [], []
    for port in ports:
        try:
            ser = _open_serial(port, baud)
        except (OSError, RuntimeError) as e:
            failed.append(f"{port}: {e}")
            continue
        try:
            if _answers(ser, motor_id, wait_s):
                answering.append(port)
        finally:
            ser.close()
            time.sleep(REOPEN_SETTLE_S)
    if len(answering) == 1:
        return answering[0]
    if answering:
        raise RuntimeError(t("box_several", id=motor_id, ports=", ".join(answering)))
    raise RuntimeError(t("box_none_answer", id=motor_id, ports=", ".join(ports), failed="; ".join(failed) or t("env_none")))


class BoxTransport(Transport):
    warmup_exchanges = WARMUP_EXCHANGES

    def __init__(self, cfg: TransportConfig, motor_id: int) -> None:
        self.cfg = cfg
        enable_ports()
        self.port = find_box_port(motor_id, cfg.baud, max(cfg.reply_wait_s, 0.05)) if cfg.port == PORT_AUTO else cfg.port
        self._ser = _open_serial(self.port, cfg.baud)

    def description(self) -> str:
        return self.port

    def exchange(self, frame: bytes, wait_s: float, done: Callable[[bytes], bool]) -> Exchange:
        self._ser.reset_input_buffer()
        t_tx = time.monotonic()
        self._ser.write(frame)
        self._ser.flush()
        t_sent = time.monotonic()
        buf, t_first, end = b"", None, t_sent + wait_s
        while time.monotonic() < end and not done(buf):
            chunk = self._ser.read(4096)
            if chunk:
                t_first = t_first if t_first is not None else time.monotonic()
                buf += chunk
            else:
                time.sleep(POLL_S)
        return Exchange(buf, t_sent - t_tx, None if t_first is None else t_first - t_sent)

    def close(self) -> None:
        self._ser.close()

    def link_fix(self) -> str:
        return t("box_link_fix")

    def check_environment(self) -> tuple[bool, str, str]:
        ok = self._ser.is_open
        return ok, t("box_env_detail", port=self.port if ok else t("env_missing")), t("box_env_fix")
