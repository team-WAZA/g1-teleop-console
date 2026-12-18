"""The web GUI with two hands on one box (Hand 1, Hand 2), against mock hands: real HTTP, no browser, no hardware."""
import itertools
import threading
import time
from dataclasses import replace

import pytest

from dex1_rs485.config import Config, TransportConfig
from dex1_rs485.gui.events import EventBus
from dex1_rs485.gui.group import HandGroup
from dex1_rs485.gui.server import GuiServer
from dex1_rs485.gui.session import HandSession
from dex1_rs485.mock import MockHand
from dex1_rs485.motion import NoPacer
from test_gui import call

PORTS = ["/dev/cu.usbmodem11601", "/dev/cu.usbmodem11603"]


@pytest.fixture
def hands(tmp_path, monkeypatch):
    """Two hands on the box transport; the ports exist and each opens a mock hand."""
    monkeypatch.setattr("dex1_rs485.gui.session.candidate_ports", lambda: PORTS)
    monkeypatch.setattr("dex1_rs485.gui.group.candidate_ports", lambda: PORTS)
    monkeypatch.setattr("dex1_rs485.gui.session.make_transport", lambda cfg: MockHand(cfg.hand.motor_id))
    cfg = replace(Config(), transport=TransportConfig(kind="box"), log_dir=str(tmp_path))
    bus = EventBus()
    ids = itertools.count(1)
    sessions = [HandSession(cfg, bus, pacer_factory=NoPacer, name=n, port_required=True, ids=ids) for n in ("hand1", "hand2")]
    group = HandGroup(sessions, bus)
    server = GuiServer(0, group, bus)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.closing.set()
    group.close()
    server.shutdown()
    server.server_close()


def s(server, name):
    return server.group.sessions[name]


def wait_all_idle(server, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if server.group._busy is None and all(x.state()["busy"] is None for x in server.group.sessions.values()):
            return
        time.sleep(0.02)
    raise AssertionError("still busy")


def next_ask(server, seen, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for e in list(server.bus._history):
            if e["type"] == "ask" and e["qid"] not in seen:
                seen.add(e["qid"])
                return e
        time.sleep(0.02)
    raise AssertionError("no question")


def connect_one(server, name, port):
    assert call(server, "connect", {"hand": name, "port": port})[0] == 202
    wait_all_idle(server)


def preflight_one(server, name):
    assert call(server, "preflight", {"hand": name})[0] == 202
    ask = next_ask(server, set())
    assert ask["hand"] == name
    assert call(server, "answer", {"qid": ask["qid"], "value": "yes"})[0] == 200
    wait_all_idle(server)


def test_a_hand_has_to_be_named_when_there_are_two(hands):
    for body in ({}, {"hand": "hand3"}, {"hand": 1}):
        status, answer = call(hands, "connect", {**body, "port": PORTS[0]})
        assert status == 400 and "hand1, hand2, both" in answer["error"]
    assert not any(x.state()["connected"] for x in hands.group.sessions.values())


def test_each_hand_needs_its_own_port(hands):
    status, body = call(hands, "connect", {"hand": "hand1"})
    assert status == 400 and "port" in body["error"]
    status, body = call(hands, "connect", {"hand": "hand1", "port": "/dev/cu.Bluetooth-Incoming-Port"})
    assert status == 400 and "/dev/cu.Bluetooth-Incoming-Port" in body["error"]
    connect_one(hands, "hand1", PORTS[0])
    status, body = call(hands, "connect", {"hand": "hand2", "port": PORTS[0]})
    assert status == 409 and PORTS[0] in body["error"] and "hand1" in body["error"]
    assert s(hands, "hand2").state()["connected"] is False


def test_one_hand_is_driven_and_the_other_is_left_alone(hands):
    connect_one(hands, "hand1", PORTS[0])
    assert s(hands, "hand1").state()["connected"] and not s(hands, "hand2").state()["connected"]
    assert s(hands, "hand1").state()["port"] == PORTS[0]
    assert call(hands, "status", {"hand": "hand2"})[0] == 409  # not connected
    msgs = [e for e in hands.bus._history if e["type"] == "msg"]
    assert msgs and all(e["hand"] == "hand1" for e in msgs)
    rows = [e for e in hands.bus._history if e["type"] == "row"]
    assert rows == [] or all(e["hand"] == "hand1" for e in rows)


def test_events_name_their_hand_and_the_stream_starts_with_every_hand(hands):
    connect_one(hands, "hand1", PORTS[0])
    first = hands.group.states()
    assert first[0] == {"type": "group", "hands": ["hand1", "hand2"], "busy": None}
    assert [e["hand"] for e in first[1:]] == ["hand1", "hand2"]
    assert first[1]["connected"] is True and first[2]["connected"] is False


def test_both_do_not_move_until_both_are_ready(hands):
    connect_one(hands, "hand1", PORTS[0])
    preflight_one(hands, "hand1")  # hand1 moved during its own preflight
    status, body = call(hands, "open", {"hand": "both"})
    assert status == 409 and "hand2" in body["error"]
    connect_one(hands, "hand2", PORTS[1])
    sent1 = len(s(hands, "hand1").ctrl.link.transport.sent)
    status, body = call(hands, "open", {"hand": "both"})
    assert status == 409 and "hand2" in body["error"] and "hand1" not in body["error"].split(":")[-1]
    wait_all_idle(hands)
    assert len(s(hands, "hand1").ctrl.link.transport.sent) == sent1  # the refused request sent nothing to hand1
    assert all((f[2] >> 4) & 7 == 0 for f in s(hands, "hand2").ctrl.link.transport.sent)  # and no torque to hand2


def test_both_connect_preflight_and_move_together(hands):
    body = {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[1]}}
    assert call(hands, "connect", body)[0] == 202
    wait_all_idle(hands)
    assert [s(hands, n).state()["port"] for n in ("hand1", "hand2")] == PORTS
    assert call(hands, "preflight", {"hand": "both"})[0] == 202
    seen = set()
    first = next_ask(hands, seen)
    assert first["hand"] == "hand1"
    assert s(hands, "hand2").state()["busy"] is None  # one hand after the other: hand2 waits
    assert call(hands, "answer", {"qid": first["qid"], "value": "yes"})[0] == 200
    second = next_ask(hands, seen)
    assert second["hand"] == "hand2" and second["qid"] != first["qid"]
    assert call(hands, "answer", {"qid": second["qid"], "value": "yes"})[0] == 200
    wait_all_idle(hands)
    assert s(hands, "hand1").state()["preflight_ok"] and s(hands, "hand2").state()["preflight_ok"]
    status, answer = call(hands, "open", {"hand": "both"})
    assert status == 202 and answer["hands"] == ["hand1", "hand2"]
    wait_all_idle(hands)
    assert all(s(hands, n).state()["telemetry"]["q"] > 4.0 for n in ("hand1", "hand2"))
    assert call(hands, "close", {"hand": "both"})[0] == 202
    wait_all_idle(hands)
    assert all(s(hands, n).state()["telemetry"]["q"] < 1.0 for n in ("hand1", "hand2"))


def test_both_connect_refuses_the_same_port_twice_and_opens_nothing(hands):
    body = {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[0]}}
    status, answer = call(hands, "connect", body)
    assert status == 409 and PORTS[0] in answer["error"]
    assert not any(x.state()["connected"] for x in hands.group.sessions.values())


def test_both_connect_only_does_the_hand_that_is_not_connected(hands):
    connect_one(hands, "hand1", PORTS[0])
    before = s(hands, "hand1").ctrl
    assert call(hands, "connect", {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[1]}})[0] == 202
    wait_all_idle(hands)
    assert s(hands, "hand1").ctrl is before and s(hands, "hand2").state()["connected"]


def test_stop_ends_a_both_preflight_and_hand2_never_starts(hands):
    call(hands, "connect", {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[1]}})
    wait_all_idle(hands)
    assert call(hands, "preflight", {"hand": "both"})[0] == 202
    ask = next_ask(hands, set())
    assert ask["hand"] == "hand1"
    assert call(hands, "stop")[0] == 200
    wait_all_idle(hands)
    assert s(hands, "hand1").state()["preflight_ok"] is not True
    assert s(hands, "hand2").state()["preflight_ok"] is None
    assert not [e for e in hands.bus._history if e["type"] == "ask" and e["hand"] == "hand2"]
    assert not any((f[2] >> 4) & 7 for f in s(hands, "hand2").ctrl.link.transport.sent)  # hand2 never got torque


def test_a_sequence_blocks_new_commands_until_it_ends(hands):
    call(hands, "connect", {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[1]}})
    wait_all_idle(hands)
    call(hands, "preflight", {"hand": "both"})
    next_ask(hands, set())
    status, body = call(hands, "status", {"hand": "hand2"})
    assert status == 409 and "preflight" in body["error"]
    call(hands, "stop")
    wait_all_idle(hands)


def test_stop_brakes_both_hands(hands):
    call(hands, "connect", {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[1]}})
    wait_all_idle(hands)
    assert call(hands, "stop")[0] == 200
    wait_all_idle(hands)
    stops = [e for e in hands.bus._history if e["type"] == "msg" and e.get("hand") in ("hand1", "hand2") and "stop" in e["text"]]
    assert {e["hand"] for e in stops} == {"hand1", "hand2"}


def ready_both(server):
    call(server, "connect", {"hand": "both", "ports": {"hand1": PORTS[0], "hand2": PORTS[1]}})
    wait_all_idle(server)
    for name in ("hand1", "hand2"):
        server.group.sessions[name].preflight_ok = True  # the preflight has its own tests; here only the move matters


def test_a_stop_pressed_while_a_both_move_is_starting_wins(hands):
    ready_both(hands)
    group = hands.group
    original = s(hands, "hand2").ready_to_move

    def stop_arrives_now():  # the request has been read; Stop lands before its hands are started
        group.stop()
        return original()

    s(hands, "hand2").ready_to_move = stop_arrives_now
    sent = [len(s(hands, n).ctrl.link.transport.sent) for n in ("hand1", "hand2")]
    status, body = call(hands, "open", {"hand": "both"})
    wait_all_idle(hands)
    assert status == 409 and "before the move started" in body["error"]  # not "busy with brake", which is luck
    for n, before in zip(("hand1", "hand2"), sent):
        assert not any((f[2] >> 4) & 7 for f in s(hands, n).ctrl.link.transport.sent[before:])  # no torque after the Stop
    del s(hands, "hand2").ready_to_move
    assert call(hands, "open", {"hand": "both"})[0] == 202  # an older Stop does not block the next request
    wait_all_idle(hands)


def test_a_both_move_does_not_start_while_a_sequence_runs(hands):
    ready_both(hands)
    group = hands.group
    group._busy = "preflight"  # a sequence started between dispatch's check and the move's own
    status, body = group._both_move("open", {}, list(group.sessions.values()))
    group._busy = None
    assert status == 409 and "preflight" in body["error"]


def test_a_double_request_starts_one_sequence_only(hands):
    ready_both(hands)
    group = hands.group
    targets = list(group.sessions.values())
    gate = threading.Event()
    steps = [(x, lambda: gate.wait(10)) for x in targets]  # both requests were checked before either started
    group._steps = lambda action, params, targets: steps
    try:
        first = group._both_sequence("status", {}, targets)
        thread = group._thread
        second = group._both_sequence("status", {}, targets)
        assert first[0] == 202 and second[0] == 409 and "status" in second[1]["error"]
        assert group._thread is thread and group._busy == "status"
    finally:
        gate.set()
        group.stop()
    wait_all_idle(hands)


def test_a_failed_connect_leaves_the_port_setting_alone(hands, monkeypatch):
    def refuse(cfg):
        raise RuntimeError("could not open")

    monkeypatch.setattr("dex1_rs485.gui.session.make_transport", refuse)
    before = s(hands, "hand1").cfg
    assert call(hands, "connect", {"hand": "hand1", "port": PORTS[0], "id": 3})[0] == 202
    wait_all_idle(hands)
    assert s(hands, "hand1").cfg == before and s(hands, "hand1").state()["port"] is None
    assert not s(hands, "hand1").state()["connected"]


def test_disconnect_gives_the_port_setting_back(hands):
    connect_one(hands, "hand1", PORTS[0])
    assert s(hands, "hand1").state()["port"] == PORTS[0]
    assert call(hands, "disconnect", {"hand": "hand1"})[0] == 202
    wait_all_idle(hands)
    assert s(hands, "hand1").state()["port"] is None  # "auto" is not shown as a port


def test_ports_lists_the_candidates_and_who_holds_them(hands):
    connect_one(hands, "hand1", PORTS[1])
    status, body = call(hands, "ports")
    assert status == 200 and body["ports"] == PORTS and body["held"] == {"hand1": PORTS[1], "hand2": None}


def test_language_switch_is_announced_for_every_hand(hands):
    before = len(hands.bus._history)
    assert call(hands, "lang", {"lang": "ja"})[0] == 200
    try:
        states = [e for e in list(hands.bus._history)[before:] if e["type"] == "state"]
        assert {e["hand"] for e in states} == {"hand1", "hand2"} and all(e["lang"] == "ja" for e in states)
    finally:
        call(hands, "lang", {"lang": "en"})


def test_single_hand_mode_ignores_the_hand_field(tmp_path):
    cfg = replace(Config(), transport=TransportConfig(kind="mock"), log_dir=str(tmp_path))
    bus = EventBus()
    only = HandSession(cfg, bus, pacer_factory=NoPacer)
    server = GuiServer(0, only, bus)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert call(server, "connect")[0] == 202
        for _ in range(200):
            if only.state()["connected"] and only.state()["busy"] is None:
                break
            time.sleep(0.02)
        assert only.state()["hand"] == "hand" and only.state()["connected"]
    finally:
        server.closing.set()
        server.group.close()
        server.shutdown()
        server.server_close()
