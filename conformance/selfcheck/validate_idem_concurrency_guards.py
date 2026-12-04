#!/usr/bin/env python3
"""
validate_idem_concurrency_guards.py — proves the two concurrency guards of
`signature.idempotency_concurrent_single_result` are SOUND, not merely quiet.

The check opens `_IDEM_RACERS` identical creates at once and requires the
idempotency key to name ONE stored result. Two things about it were wrong on
2026-12-03/04 and this gate is what would have caught them:

  1. The barrier profile server was given its raised listen backlog AFTER
     construction (`srv.request_queue_size = 128`). `TCPServer.__init__` calls
     `server_activate()`, which calls `socket.listen(self.request_queue_size)`,
     so the kernel had already been told 5 and the assignment was a no-op.
     PART B measures the backlog the kernel is actually given.

  2. The predicate returned INCONCLUSIVE as soon as ANY racer showed a status
     of 0, before it compared the ids. One dropped connection therefore hid a
     flagrant violation: seven answered racers carrying seven DIFFERENT
     checkout ids scored "not tested". `merchant.py` exits 0 when there are no
     deviations, so a violating merchant passed. PART A pins the verdict for
     every mixture of drops and provable defects.

The rule PART A encodes: a drop is not an answer, but it is also not an
amnesty. Anything provable from the racers that WERE answered is judged;
INCONCLUSIVE is reserved for the cases where nothing about duplicates was
observed at all.

Exit 0 = both guards sound; 1 = a guard is unsound.
"""
import sys, pathlib, socket

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "conformance" / "checks"))
import merchant_checks_04_08_events as ev                 # noqa: E402
from engine import CLEAN, DEVIATION, INCONCLUSIVE         # noqa: E402

N = ev._IDEM_RACERS


class _Body:
    """The shape the predicate reads: an object carrying a parsed .json dict."""
    def __init__(self, j):
        self.json = j


def _probe(statuses, ids, arrived=N, n=N):
    return _Body({"n": n, "fetches_arrived": arrived,
                  "statuses": list(statuses), "ids": list(ids)})


_ONE = ["co_same"] * N
_ALL_DIFFERENT = [f"co_{i}" for i in range(N)]

# (label, probe, required verdict)
CASES = [
    # --- provable defects that a drop must NOT hide -------------------------
    ("one drop, seven distinct ids",
     _probe([0] + [200] * (N - 1), [None] + _ALL_DIFFERENT[1:], arrived=N - 1),
     DEVIATION),
    ("one drop, answered ids agree but one answered 500",
     _probe([0, 500] + [200] * (N - 2), [None] + _ONE[1:], arrived=N - 1),
     DEVIATION),
    ("one drop, answered ids agree but the rest answered 409",
     _probe([0] + [409] * (N - 1), [None] + _ONE[1:], arrived=N - 1),
     DEVIATION),
    ("no drop, barrier saw nothing, eight distinct ids",
     _probe([200] * N, _ALL_DIFFERENT, arrived=0),
     DEVIATION),
    ("one drop, an answered racer carries an empty id",
     _probe([0] + [200] * (N - 1), [None, ""] + _ONE[2:], arrived=N - 1),
     DEVIATION),
    ("no drop, eight distinct ids",
     _probe([200] * N, _ALL_DIFFERENT),
     DEVIATION),

    # --- genuinely undecidable ---------------------------------------------
    ("seven drops, one answer, so no duplicate pair was observed",
     _probe([0] * (N - 1) + [200], [None] * (N - 1) + ["co_same"], arrived=1),
     INCONCLUSIVE),
    ("no drop, ids agree, but the barrier saw nothing",
     _probe([200] * N, _ONE, arrived=0),
     INCONCLUSIVE),

    # --- the requirement demonstrated --------------------------------------
    ("every racer answered with the one id",
     _probe([200] * N, _ONE),
     CLEAN),
    ("one drop, the seven answered all carry the one id",
     _probe([0] + [200] * (N - 1), [None] + _ONE[1:], arrived=N - 1),
     CLEAN),

    # --- structural, unchanged ---------------------------------------------
    ("body is not an object", _Body(None), DEVIATION),
    ("statuses shorter than n", _probe([200] * (N - 1), _ONE), DEVIATION),
    ("fewer than two racers", _probe([200, 200], ["a", "a"], n=1), DEVIATION),
]


def part_a():
    bad = []
    for label, probe, want in CASES:
        got = ev.p_idem_concurrent_single_result(probe)
        ok = got == want
        print(f"  {'OK  ' if ok else 'FAIL'} {label}: want {want}, got {got}")
        if not ok:
            bad.append(label)
    return bad


def part_b():
    """Measure the backlog the kernel is told, by recording listen()."""
    seen = []
    real = socket.socket.listen

    def spy(self, backlog=None):
        seen.append(backlog)
        return real(self) if backlog is None else real(self, backlog)

    socket.socket.listen = spy
    try:
        srv = ev._barrier_server()
    finally:
        socket.socket.listen = real
    srv.server_close()
    want_at_least = 2 * N
    print(f"  listen() was called with {seen}")
    if not seen:
        print("  FAIL no listen() call was recorded, so nothing was measured")
        return ["no listen call"]
    if seen[0] is None or seen[0] < want_at_least:
        print(f"  FAIL backlog {seen[0]} is below {want_at_least} "
              f"({N} racers burst at once, so the surplus is dropped)")
        return [f"backlog {seen[0]}"]
    print(f"  OK   backlog {seen[0]} is at or above {want_at_least}")
    return []


def main():
    print("PART A — the predicate verdict for every mixture of drops and defects")
    bad_a = part_a()
    print("\nPART B — the listen backlog the barrier server gives the kernel")
    bad_b = part_b()
    failures = bad_a + bad_b
    print()
    if failures:
        print(f"idem-concurrency-guards: FAIL ({len(failures)}) -> "
              + "; ".join(failures))
        return 1
    print(f"idem-concurrency-guards: PASS ({len(CASES)} verdicts pinned, "
          f"backlog measured)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
