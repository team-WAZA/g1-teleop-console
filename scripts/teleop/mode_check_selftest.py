#!/usr/bin/env python3
"""Self-test for mode_check.py with a fake MotionSwitcher (no robot, no SDK needed).

    python3 -I scripts/teleop/mode_check_selftest.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mode_check as mc  # noqa: E402


class FakeMsc:
    """Fails the first `flaky` RPCs, then behaves. `name` is the running controller ("" = released)."""

    def __init__(self, name="ai", flaky=0, release_works=True):
        self.name, self.flaky, self.release_works = name, flaky, release_works

    def _maybe_fail(self):
        if self.flaky > 0:
            self.flaky -= 1
            raise RuntimeError("[ClientStub] send request error")

    def CheckMode(self):
        self._maybe_fail()
        return 0, {"name": self.name}

    def ReleaseMode(self):
        self._maybe_fail()
        if self.release_works:
            self.name = ""
        return 0, None

    def SelectMode(self, nameOrAlias):
        self._maybe_fail()
        self.name = nameOrAlias
        return 0, None


def no_sleep(_):
    return None


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    return cond


def main():
    r = []
    r.append(check(mc.check_mode(FakeMsc("ai"), sleep=no_sleep) == "ai", "check_mode: running controller name"))
    r.append(check(mc.check_mode(FakeMsc(""), sleep=no_sleep) == "", "check_mode: released is empty string"))
    r.append(check(mc.check_mode(FakeMsc("ai", flaky=3), sleep=no_sleep) == "ai", "check_mode: retries intermittent RPC errors"))
    r.append(check(mc.check_mode(FakeMsc("ai", flaky=99), sleep=no_sleep) is None, "check_mode: None when it never answers"))
    ok, msg = mc.release(FakeMsc("ai", flaky=2), sleep=no_sleep)
    r.append(check(ok and "Released" in msg, "release: succeeds after flaky RPCs, prints the launcher's keyword"))
    ok, msg = mc.release(FakeMsc(""), sleep=no_sleep)
    r.append(check(ok and "Already in debug state" in msg, "release: already released"))
    ok, _ = mc.release(FakeMsc("ai", release_works=False), sleep=no_sleep)
    r.append(check(not ok, "release: reports failure when the controller stays up"))
    ok, msg = mc.restore(FakeMsc("", flaky=2), sleep=no_sleep)
    r.append(check(ok and "Restored" in msg, "restore: succeeds, prints the launcher's keyword"))
    r.append(check(mc.motors_enabled({i: 1 for i in mc.ARM_CORE}) == "enabled", "motors_enabled: all arm joints mode 1"))
    r.append(check(mc.motors_enabled({**{i: 1 for i in mc.ARM_CORE}, 15: 0}) == "disabled", "motors_enabled: one joint off"))
    r.append(check(mc.motors_enabled({}) == "unknown", "motors_enabled: no state"))
    print(f"\n{sum(r)}/{len(r)} passed")
    return 0 if all(r) else 1


if __name__ == "__main__":
    sys.exit(main())
