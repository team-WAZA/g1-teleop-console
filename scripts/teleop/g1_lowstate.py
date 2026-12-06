"""Shared helpers for reading rt/lowstate and rt/lowcmd (used by launch_on_damping.py and teleop_cmd.py).

Requires unitree_sdk2py, so run with the tv environment's Python.
"""
from __future__ import annotations

import threading
import time
from typing import Any

# DDS domain ID on the robot side (Unitree default)
DDS_DOMAIN_ID = 0
LOWSTATE_TOPIC = "rt/lowstate"
LOWCMD_TOPIC = "rt/lowcmd"
# Main arm motor indices; same as ARM_CORE in mode_check.py (shared by G1_29 / G1_23)
ARM_CORE_MOTORS: tuple[int, ...] = (15, 16, 17, 18, 19, 22, 23, 24, 25, 26)
# Meaning of motor_state[].mode
MODE_ENABLED = 1
# An rt/lowcmd rate above this means someone (e.g. ai) is publishing.
# Measured: ai running about 1000 Hz / teleop about 246 Hz / debug state 0 Hz
LOWCMD_BUSY_HZ = 50.0


class LowStateWatcher:
    """Holds the latest rt/lowstate and the rt/lowcmd receive count."""

    def __init__(self, iface: str) -> None:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, LowState_

        ChannelFactoryInitialize(DDS_DOMAIN_ID, iface)
        self._lock = threading.Lock()
        self._state: Any = None
        self._state_time = 0.0
        self._lowcmd_count = 0
        self._last_cmd: Any = None
        self._sub_state = ChannelSubscriber(LOWSTATE_TOPIC, LowState_)
        self._sub_state.Init(self._on_state, 10)
        self._sub_cmd = ChannelSubscriber(LOWCMD_TOPIC, LowCmd_)
        self._sub_cmd.Init(self._on_cmd, 10)

    def _on_state(self, msg: Any) -> None:
        with self._lock:
            self._state = msg
            self._state_time = time.monotonic()

    def _on_cmd(self, msg: Any) -> None:
        with self._lock:
            self._lowcmd_count += 1
            self._last_cmd = msg

    def wait_first(self, timeout_s: float) -> bool:
        """Wait for the first rt/lowstate. Returns True if one arrives."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            if self.state_age() is not None:
                return True
            time.sleep(0.05)
        return False

    def state_age(self) -> float | None:
        """Seconds since the last rt/lowstate, or None if none has been received."""
        with self._lock:
            return None if self._state is None else time.monotonic() - self._state_time

    def arm_modes(self) -> list[int]:
        """Distinct mode values of the main arm motors (ascending). [1] if all are powered."""
        with self._lock:
            msg = self._state
        if msg is None:
            return []
        return sorted({int(msg.motor_state[i].mode) for i in ARM_CORE_MOTORS})

    def standing(self) -> tuple[bool, str]:
        """Whether the stock motion controller (ai) is holding the robot standing. If the max leg (0-11) kp in rt/lowcmd is 0, it is damping (rt/arm_sdk has no effect)."""
        with self._lock:
            c = self._last_cmd
        if c is None:
            return False, "rt/lowcmd not received (stock motion controller is stopped)"
        kp = max(float(c.motor_cmd[i].kp) for i in range(12))
        kd = max(float(c.motor_cmd[i].kd) for i in range(12))
        if kp <= 0.0:
            kind = "damping (leg kp=0)" if kd > 0.0 else "zero torque (leg kp=0, kd=0)"
            return False, (f"Stock motion controller is in {kind}. rt/arm_sdk only works while standing. "
                           "Stand the robot with the remote (L2+B damping -> L2+UP ready state -> R1+X Regular mode)")
        return True, f"standing (max leg kp {kp:.0f})"

    def motors(self) -> list[tuple[int, int, int]]:
        """Return (mode, temperature (larger of the two), error code) per motor in index order. Empty if no state has arrived yet."""
        with self._lock:
            msg = self._state
        if msg is None:
            return []
        return [(int(m.mode), max(int(m.temperature[0]), int(m.temperature[1])), int(m.motorstate)) for m in msg.motor_state[:29]]

    def lowcmd_count(self) -> int:
        """Number of rt/lowcmd messages received so far."""
        with self._lock:
            return self._lowcmd_count

    def lowcmd_hz(self, window_s: float) -> float:
        """Count for window_s seconds and return the rt/lowcmd receive rate."""
        start = self.lowcmd_count()
        time.sleep(window_s)
        return (self.lowcmd_count() - start) / window_s
