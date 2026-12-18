"""The box transport, with a fake serial port in front of the mock hand (no hardware, no pyserial needed)."""
import sys
import threading
import time
import types

import pytest

from dex1_rs485 import box
from dex1_rs485.cli import main
from dex1_rs485.config import Config, TransportConfig
from dex1_rs485.gui.events import EventBus
from dex1_rs485.gui.session import HandSession
from dex1_rs485.link import Link
from dex1_rs485.jsonl_log import NullLog
from dex1_rs485.mock import MockHand
from dex1_rs485.motion import NoPacer
from dex1_rs485.protocol import build_query


@pytest.fixture(autouse=True)
def no_real_usb(monkeypatch):
    """The suite must never send a USB request to a real box, also on a Mac with one plugged in."""
    monkeypatch.setattr(box, "_needs_vendor_open", lambda: False)


class FakeSerial:
    """A port with a hand behind it (or nothing: hand=None). write() makes the reply ready to read."""

    opened: list = []

    def __init__(self, hand: MockHand | None) -> None:
        self.hand, self._rx, self.closed, self.written = hand, b"", False, []

    def write(self, data: bytes) -> None:
        self.written.append(data)
        if self.hand is not None:
            self._rx += self.hand.exchange(data, 0.0, lambda b: False).raw

    @property
    def is_open(self) -> bool:
        return not self.closed

    def flush(self) -> None: ...

    def reset_input_buffer(self) -> None:
        self._rx = b""

    def read(self, n: int) -> bytes:
        out, self._rx = self._rx[:n], self._rx[n:]
        return out

    def close(self) -> None:
        self.closed = True


def patch_ports(monkeypatch, hands: dict[str, MockHand | None], busy: tuple[str, ...] = ()):
    def open_serial(port, baud):
        if port in busy:
            raise OSError(f"could not exclusively lock port {port}")
        return FakeSerial(hands[port])

    monkeypatch.setattr(box, "_open_serial", open_serial)
    monkeypatch.setattr(box, "candidate_ports", lambda: list(hands))


def test_auto_picks_the_only_port_that_answers(monkeypatch):
    patch_ports(monkeypatch, {"/dev/cu.usbmodem1": None, "/dev/cu.usbmodem3": MockHand(7)})
    assert box.find_box_port(7, 6_000_000, 0.05) == "/dev/cu.usbmodem3"


def test_auto_refuses_when_two_ports_answer(monkeypatch):
    patch_ports(monkeypatch, {"/dev/a": MockHand(7), "/dev/b": MockHand(7)})
    with pytest.raises(RuntimeError, match="more than one port"):
        box.find_box_port(7, 6_000_000, 0.05)


def test_auto_ignores_a_hand_with_another_id(monkeypatch):
    patch_ports(monkeypatch, {"/dev/a": MockHand(3)})
    with pytest.raises(RuntimeError, match="no hand answered as id 7"):
        box.find_box_port(7, 6_000_000, 0.05)


def test_busy_port_is_reported_not_hidden(monkeypatch):
    patch_ports(monkeypatch, {"/dev/a": MockHand(7), "/dev/b": None}, busy=("/dev/b",))
    assert box.find_box_port(7, 6_000_000, 0.05) == "/dev/a"
    patch_ports(monkeypatch, {"/dev/a": None}, busy=("/dev/a",))
    with pytest.raises(RuntimeError, match="exclusively lock"):
        box.find_box_port(7, 6_000_000, 0.05)


def test_no_ports_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(box, "candidate_ports", lambda: [])
    with pytest.raises(RuntimeError, match="no box serial port"):
        box.find_box_port(7, 6_000_000, 0.05)


def test_named_linux_ports_win_over_raw_ones(monkeypatch):
    monkeypatch.setattr(box.glob, "glob", lambda pat: {box.LINUX_NAMED: ["/dev/rcom_ch2", "/dev/rcom_ch1"]}.get(pat, ["/dev/ttyCH343USB0"]))
    assert box.candidate_ports() == ["/dev/rcom_ch1", "/dev/rcom_ch2"]


def test_exchange_returns_the_reply_and_timing(monkeypatch):
    patch_ports(monkeypatch, {"/dev/x": MockHand(7)})
    tr = box.BoxTransport(TransportConfig(kind="box", port="/dev/x"), 7)
    link = Link(tr, 7, log=NullLog())
    reply = link.txrx(build_query(7))
    assert reply is not None and reply.motor_id == 7
    assert link.last_first_rx_ms is not None and tr.description() == "/dev/x"
    tr.close()


def test_exchange_gives_up_after_wait(monkeypatch):
    patch_ports(monkeypatch, {"/dev/x": None})
    tr = box.BoxTransport(TransportConfig(kind="box", port="/dev/x"), 7)
    t0 = time.monotonic()
    ex = tr.exchange(build_query(7), 0.02, lambda b: False)
    assert ex.raw == b"" and ex.first_rx_s is None and time.monotonic() - t0 < 0.5


def test_cli_probe_and_preflight_checks_via_box(monkeypatch, tmp_path, capsys):
    patch_ports(monkeypatch, {"/dev/x": MockHand(7)})
    base = ["--transport", "box", "--log-dir", str(tmp_path)]
    for extra in ([], ["--box-port", "/dev/x"]):
        with pytest.raises(SystemExit) as e:
            main([*base, *extra, "probe"])
        assert e.value.code == 0
    assert "id=7 OK" in capsys.readouterr().out


def test_gui_session_connects_and_runs_preflight_through_the_box(monkeypatch, tmp_path):
    hand = MockHand(7)
    patch_ports(monkeypatch, {"/dev/x": hand})
    cfg = Config(transport=TransportConfig(kind="box"), log_dir=str(tmp_path))
    bus = EventBus()
    session = HandSession(cfg, bus, answer_timeout_s=5.0, pacer_factory=NoPacer)
    status, _ = session.do("connect", {})
    assert status == 202
    wait_idle(session)
    assert session.ctrl is not None
    texts = [e.get("text", "") for e in bus._history]
    assert any("via /dev/x" in x for x in texts)
    session.do("preflight", {})
    answer_questions(bus, session)
    wait_idle(session)
    assert session.preflight_ok is True
    session.close()


def wait_idle(session, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if session.state()["busy"] is None:
            return
        time.sleep(0.02)
    raise AssertionError("session stayed busy")


def answer_questions(bus, session, timeout=30.0):
    """The preflight asks one visual question; answer it like a person would."""
    end = time.monotonic() + timeout
    answered = threading.Event()
    while time.monotonic() < end and not answered.is_set():
        for event in list(bus._history):
            if event.get("type") == "ask" and session.prompter.answer(event["qid"], "yes"):
                answered.set()
                break
        time.sleep(0.02)
    assert answered.is_set()


def fake_usb(monkeypatch, *devices):
    """pyusb with these devices on the bus (none: no box)."""
    def find(**kw):
        assert kw == {"find_all": True, "idVendor": 0x1A86, "idProduct": 0x55EC}
        return iter(devices)

    core = types.SimpleNamespace(find=find, USBError=type("USBError", (OSError,), {}))
    monkeypatch.setitem(sys.modules, "usb", types.SimpleNamespace(core=core))
    monkeypatch.setitem(sys.modules, "usb.core", core)
    return core


def test_enable_ports_sends_the_wch_open_request_for_both_ports(monkeypatch):
    calls = []
    device = types.SimpleNamespace(ctrl_transfer=lambda *a: calls.append(a) or 0)
    fake_usb(monkeypatch, device)
    monkeypatch.setattr(box, "_needs_vendor_open", lambda: True)
    box.enable_ports()
    assert calls == [(0x40, 0xC1, 0x0001, 0, None, 1000), (0x40, 0xC1, 0x0101, 0, None, 1000)]


def test_enable_ports_reports_a_missing_box_and_usb_errors(monkeypatch):
    monkeypatch.setattr(box, "_needs_vendor_open", lambda: True)
    fake_usb(monkeypatch)
    with pytest.raises(RuntimeError, match="not on the USB bus"):
        box.enable_ports()
    core = fake_usb(monkeypatch, types.SimpleNamespace(ctrl_transfer=lambda *a: (_ for _ in ()).throw(core.USBError("denied"))))
    with pytest.raises(RuntimeError, match="denied"):
        box.enable_ports()


def test_enable_ports_switches_on_every_box_when_there_are_two(monkeypatch):
    calls = {"a": [], "b": []}
    devices = [types.SimpleNamespace(ctrl_transfer=lambda *a, k=k: calls[k].append(a) or 0) for k in calls]
    fake_usb(monkeypatch, *devices)
    monkeypatch.setattr(box, "_needs_vendor_open", lambda: True)
    box.enable_ports()
    assert [len(c) for c in calls.values()] == [2, 2]  # both UARTs of both boxes


def test_missing_pyserial_is_reported_in_the_chosen_language(monkeypatch):
    monkeypatch.setitem(sys.modules, "serial", None)  # an import would fail
    from dex1_rs485.i18n import language, set_language
    before = language()
    try:
        for lang, word in (("en", "needs pyserial"), ("ja", "要る")):
            set_language(lang)
            with pytest.raises(RuntimeError, match=word):
                box._open_serial("/dev/x", 6_000_000)
    finally:
        set_language(before)


def test_enable_ports_does_nothing_off_macos(monkeypatch):
    monkeypatch.setitem(sys.modules, "usb", None)  # an import would fail
    box.enable_ports()
