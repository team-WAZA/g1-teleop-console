"""One GUI, one or two hands. Routes each action to the hand named in the request, or to both ("both").

Rules for "both" (a person asked for them; they are the safe ones):
- a move (open, close, go) starts only if BOTH hands are connected and past the preflight, and every hand accepts the
  request; if one hand cannot start, the other is stopped too;
- connect, preflight, zero, status and disconnect run one hand after the other (one USB device carries both ports,
  and the calibration question is asked once per hand);
- Stop brakes every hand and ends a running sequence; a new sequence cannot start while one runs.
"""
from __future__ import annotations

import threading

from ..box import candidate_ports
from ..i18n import t
from .events import EventBus
from .session import MOVES, HandSession

BOTH = "both"
SEQUENCE = ("connect", "disconnect", "status", "preflight", "zero")  # one hand after the other
DONE_WHEN = {"connect": lambda s: s.ctrl is not None, "preflight": lambda s: s.preflight_ok is True}


class HandGroup:
    def __init__(self, sessions: list[HandSession], bus: EventBus) -> None:
        self.sessions = {s.name: s for s in sessions}
        self.bus = bus
        self._lock = threading.Lock()  # a Stop and the start of the next step of a sequence never interleave
        self._cancel = threading.Event()
        self._stops = 0  # how many Stops so far; a move that saw the count change while it was starting does not start
        self._busy: str | None = None
        self._thread: threading.Thread | None = None

    # --- what the page is told ---------------------------------------------------------------------------------
    def group_state(self) -> dict:
        return {"hands": list(self.sessions), "busy": self._busy}

    def states(self) -> list[dict]:
        return [{"type": "group", **self.group_state()}] + [{"type": "state", **s.state()} for s in self.sessions.values()]

    def _publish_group(self) -> None:
        self.bus.publish("group", **self.group_state())

    def _say(self, text: str, level: str = "warn") -> None:
        self.bus.publish("msg", text=text, level=level, hand=None)

    # --- entry point -------------------------------------------------------------------------------------------
    def dispatch(self, action: str, params: dict) -> tuple[int, dict]:
        if action in ("stop", "brake"):
            return 200, self.stop()
        if action == "lang":
            return self._language(params)
        if action == "answer":
            return self._answer(params)
        if action == "ports":
            return 200, self._ports()
        if self._busy:
            return 409, {"error": t("gui_busy", name=self._busy)}
        targets = self._targets(params)
        if isinstance(targets, tuple):
            return targets
        if len(targets) == 1:
            return self._one(targets[0], action, params)
        return self._both(action, params, targets)

    def _targets(self, params: dict):
        if len(self.sessions) == 1:
            return list(self.sessions.values())
        hand = params.get("hand")
        if hand == BOTH:
            return list(self.sessions.values())
        if isinstance(hand, str) and hand in self.sessions:
            return [self.sessions[hand]]
        return 400, {"error": t("gui_bad_hand", value=repr(hand), hands=", ".join([*self.sessions, BOTH]))}

    # --- one hand ----------------------------------------------------------------------------------------------
    def _one(self, session: HandSession, action: str, params: dict) -> tuple[int, dict]:
        if action == "connect":
            taken = self._taken(params.get("port"), exclude=session)
            if taken:
                return taken
        return session.do(action, params)

    def _taken(self, port, exclude: HandSession | None) -> tuple[int, dict] | None:
        if not isinstance(port, str) or not port:
            return None
        for other in self.sessions.values():
            if other is not exclude and other.connected_port() == port:
                return 409, {"error": t("gui_port_taken", port=port, hand=other.name)}
        return None

    # --- both hands --------------------------------------------------------------------------------------------
    def _both(self, action: str, params: dict, targets: list[HandSession]) -> tuple[int, dict]:
        if action in MOVES:
            return self._both_move(action, params, targets)
        if action in SEQUENCE:
            return self._both_sequence(action, params, targets)
        return 404, {"error": t("gui_unknown_action", name=action)}

    def _both_move(self, action: str, params: dict, targets: list[HandSession]) -> tuple[int, dict]:
        stops_seen = self._stops  # a Stop after this point was pressed after the request, so it must win
        not_ready = [s.name for s in targets if not s.ready_to_move()]
        if not_ready:
            return 409, {"error": t("gui_need_both", hands=", ".join(not_ready))}
        with self._lock:  # Stop either comes first (we see it and move nothing) or after the starts (it then stops them)
            if self._stops != stops_seen:
                return 409, {"error": t("gui_move_cancelled")}
            if self._busy:  # a sequence began between the caller's check and now
                return 409, {"error": t("gui_busy", name=self._busy)}
            return self._start_all(action, params, targets)

    def _start_all(self, action: str, params: dict, targets: list[HandSession]) -> tuple[int, dict]:
        """Prepares every hand, then starts every hand. The caller holds self._lock."""
        jobs = []
        for s in targets:
            prepared = s.prepare(action, params)  # refuses a hand that became busy since the readiness check
            if isinstance(prepared, tuple):
                return prepared[0], {"error": f"{s.name}: {prepared[1]['error']}"}
            jobs.append((s, prepared))
        started = []
        for s, job in jobs:
            status, body = s.start(action, job)
            if status != 202:  # nothing is left half-started: stop the hands that did start
                for done in started:
                    done.stop()
                return status, {"error": f"{s.name}: {body.get('error', '')}"}
            started.append(s)
        return 202, {"started": action, "hands": [s.name for s in started]}

    def _both_sequence(self, action: str, params: dict, targets: list[HandSession]) -> tuple[int, dict]:
        steps = self._steps(action, params, targets)
        if isinstance(steps, tuple):
            return steps
        if not steps:
            self._say(t("gui_nothing_to_do"), "info")
            return 200, {"started": None}
        with self._lock:
            if self._busy:  # dispatch checked outside the lock: a double request gets here twice, only one may run
                return 409, {"error": t("gui_busy", name=self._busy)}
            self._cancel.clear()
            self._busy = action
            thread = self._thread = threading.Thread(target=self._run_sequence, args=(action, steps), name=f"dex1-group-{action}", daemon=True)
        self._publish_group()
        thread.start()
        return 202, {"started": action, "hands": [s.name for s, _ in steps]}

    def _steps(self, action: str, params: dict, targets: list[HandSession]):
        """[(session, job)] in order, all checked up front, or an (HTTP status, body) refusal."""
        ports = params.get("ports") if isinstance(params.get("ports"), dict) else {}
        if action == "connect":
            targets = [s for s in targets if s.ctrl is None]
            refused = self._port_clash(targets, ports)
            if refused:
                return refused
        elif action == "disconnect":
            targets = [s for s in targets if s.ctrl is not None]
        steps = []
        for s in targets:
            own = {**params, "port": ports.get(s.name)} if action == "connect" else params
            prepared = s.prepare(action, own)
            if isinstance(prepared, tuple):
                return prepared[0], {"error": f"{s.name}: {prepared[1]['error']}"}
            steps.append((s, prepared))
        return steps

    def _port_clash(self, targets: list[HandSession], ports: dict) -> tuple[int, dict] | None:
        """A port already held by a hand, or chosen for two hands at once, is refused before anything is opened."""
        owner = {s.connected_port(): s.name for s in self.sessions.values() if s.connected_port()}
        for s in targets:
            port = ports.get(s.name)
            if port and port in owner:
                return 409, {"error": t("gui_port_taken", port=port, hand=owner[port])}
            if port:
                owner[port] = s.name
        return None

    def _run_sequence(self, action: str, steps: list) -> None:
        try:
            for session, job in steps:
                with self._lock:  # Stop either comes first (we see it) or after the start (it then stops this hand)
                    if self._cancel.is_set():
                        break
                    status, body = session.start(action, job)
                if status != 202:
                    self._say(f"{session.name}: {body.get('error', '')}")
                    break
                session.wait()
                done = DONE_WHEN.get(action)
                if done is not None and not done(session):
                    self._say(t("gui_seq_stopped", hand=session.name, action=action))
                    break
        finally:
            with self._lock:
                self._busy = None
            self._publish_group()

    # --- not tied to one hand ----------------------------------------------------------------------------------
    def stop(self) -> dict:
        with self._lock:
            self._stops += 1
            self._cancel.set()
            for s in self.sessions.values():
                s.stop()
        return {"stopping": True}

    def _language(self, params: dict) -> tuple[int, dict]:
        first, *others = self.sessions.values()
        status, body = first.do("lang", params)
        if status == 200:
            for s in others:
                s.publish_state()
        return status, body

    def _answer(self, params: dict) -> tuple[int, dict]:
        qid, value = params.get("qid"), params.get("value")
        if isinstance(qid, int) and value in ("ok", "yes", "no") and any(s.prompter.answer(qid, value) for s in self.sessions.values()):
            return 200, {"ok": True}
        return 409, {"error": "no such question"}

    def _ports(self) -> dict:
        first = next(iter(self.sessions.values()))
        ports = candidate_ports() if first.cfg.transport.kind == "box" else []
        return {"ports": ports, "held": {s.name: s.connected_port() for s in self.sessions.values()}}

    def close(self) -> None:
        with self._lock:
            self._cancel.set()
        if self._thread is not None:
            self._thread.join(15.0)
        for s in self.sessions.values():
            s.close()
