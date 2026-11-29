#!/usr/bin/env python3
"""
check_targets.py — the wave target gate (PLAN-v3 §2.3, D1-14).

A wave commits to a LIST of register ids it will convert to CHECK at a spec version;
the list is data (coverage/wave<N>_targets_<ver>.json), clocked and pinned:

  {wave, version, spec_pin, review_by, clock_tier: pin-only, ids: [...],
   blocked: {id: "<task-id>: reason"}, owner_tasks: [...]}

Gate: every id in `ids` is CHECK at `version` in the export (a fresh matrix export by
default, `--export FILE` for a committed/scratch one) — an id that is not CHECK is a `gap`
finding UNLESS `blocked` names it with a task id (D<lane>-<n>[a-z]) and `--allow-blocked`
is given (mid-wave: run_suite passes it; at wave close the sheet runs WITHOUT it, so
`blocked` must be empty). A `blocked` value that is not "<task-id>: reason", a blocked id
that is not in `ids`, an expired review_by or a spec_pin that drifted from
SOURCES.lock.json is red too. Wave files are registered in expiry_registers.json.

    python3 conformance/coverage/check_targets.py conformance/coverage/wave1_targets_0825.json
    python3 conformance/coverage/check_targets.py --allow-blocked conformance/coverage/wave*_targets_*.json
    python3 conformance/coverage/check_targets.py --selftest
Exit 0 = every listed id CHECK (blocked empty, or allowed); 1 = a finding (named); 2 = usage.
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common.jsonform import dump_like  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.dirname(HERE)
ROOT = os.path.dirname(CONF)
sys.path.insert(0, HERE)
LOCK = os.path.join(CONF, "SOURCES.lock.json")
TASK_ID = re.compile(r"^D\d-\d+[a-z]?: .+")


def lock_pins(path=LOCK):
    d = json.load(open(path))
    return {v: (e.get("commit") or "")[:8] for v, e in d.get("spec", {}).get("versions", {}).items()}


def evaluate(doc, export, pins, today, allow_blocked, name):
    """Pure. -> (rc, lines, stats{n, check, blocked, gap}). `export` is a coverage export
    ({versions: {v: {rows: [{id, status}]}}})."""
    fails = []
    ver = doc.get("version")
    ids = list(doc.get("ids") or [])
    blocked = dict(doc.get("blocked") or {})
    for k in ("wave", "version", "spec_pin", "review_by", "ids"):
        if k not in doc:
            fails.append(f"{name}: field `{k}` missing")
    try:
        if date.fromisoformat(str(doc.get("review_by"))) < today:
            fails.append(f"{name}: expired (review_by {doc.get('review_by')} < {today.isoformat()})")
    except ValueError:
        fails.append(f"{name}: review_by {doc.get('review_by')!r} is not an ISO date")
    if doc.get("spec_pin") != pins.get(ver):
        fails.append(f"{name}: spec_pin {doc.get('spec_pin')!r} != SOURCES.lock {pins.get(ver)!r} for {ver}")
    for bid, why in blocked.items():
        if bid not in ids:
            fails.append(f"{name}: blocked id {bid} is not in ids[]")
        if not isinstance(why, str) or not TASK_ID.match(why):
            fails.append(f"{name}: blocked[{bid}] = {why!r} must name a task id (\"D<lane>-<n>: reason\")")
    status = {r.get("id"): r.get("status") for r in ((export.get("versions") or {}).get(ver) or {}).get("rows", [])}
    n_check = n_blocked = n_gap = 0
    for rid in ids:
        st = status.get(rid)
        if st == "check":
            n_check += 1
        elif rid in blocked:
            n_blocked += 1
            if not allow_blocked:
                fails.append(f"{name}: {rid} is {st or 'absent'} — blocked by {blocked[rid]} (wave not closed: run with --allow-blocked mid-wave)")
        else:
            n_gap += 1
            fails.append(f"{name}: {rid} is {st or 'absent from the register'} at {ver}, not CHECK (gap)")
    st = {"n": len(ids), "check": n_check, "blocked": n_blocked, "gap": n_gap}
    return (1 if fails else 0), fails, st


HORIZON_DAYS = 90          # pin-only tier (decision 23); the wave files are pin-only


def stamp(path, st, pin, today=None, findings=0, note=None, refuse=False):
    """Record this read on a wave target file and re-clock it. Returns the new review_by,
    or None when it refuses.

    decision 49: the horizon is measured from a recorded re-read, so stamping is what moves
    `review_by`, and the tool that performed the read is the tool that writes the record —
    a record written anywhere else could claim a read that never ran. `refuse` is for a read
    that found something: a clock is not re-dated on a failed review.
    """
    if refuse:
        return None
    today = today or date.today()
    doc = json.load(open(path))
    review_by = (today + timedelta(days=HORIZON_DAYS)).isoformat()
    doc["review_by"] = review_by
    rec = {"date": today.isoformat(), "spec_pin": pin, "ids": st["n"],
           "ids_check": st["check"], "blocked": st["blocked"], "findings": findings,
           "tool": "conformance/coverage/check_targets.py --stamp"}
    if note:
        rec["note"] = note
    doc["last_reread"] = rec
    # `ids` and `blocked` are the long fields and stay last, so the diff is the clock only
    for key in ("ids", "blocked", "owner_tasks"):
        if key in doc:
            doc[key] = doc.pop(key)
    dump_like(path, doc)
    return review_by


def run(files, export_path=None, allow_blocked=False, today=None, do_stamp=False, notes=None):
    today = date.fromisoformat(today) if today else date.today()
    if export_path:
        export = json.load(open(export_path))
    else:
        import matrix
        export = matrix.export_json()
    pins = lock_pins()
    rc_all = 0
    for f in files:
        name = os.path.basename(f)
        doc = json.load(open(f))
        rc, lines, st = evaluate(doc, export, pins, today, allow_blocked, name)
        for l in lines:
            print(f"  ✗ {l}")
        tail = "" if not st["blocked"] else (" (excused: --allow-blocked)" if allow_blocked else "")
        print(f"{name}: {st['check']}/{st['n']} ids CHECK at {doc.get('version')} · blocked {st['blocked']}{tail}")
        if do_stamp:
            pin = pins.get(doc.get("version"))
            new_rb = stamp(f, st, pin, today=today, findings=0 if rc == 0 else 1,
                           note=notes.get(name) if notes else None, refuse=rc != 0)
            print(f"  {'stamped: review_by -> ' + new_rb if new_rb else 'NOT stamped: the read found something'}")
        rc_all |= rc
    print(f"wave-targets: {'PASS' if rc_all == 0 else 'FAIL'}")
    return rc_all


def selftest():
    bad = 0

    def case(label, ok, detail=""):
        nonlocal bad
        print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"  <-- {detail}"))
        bad += 0 if ok else 1

    export = {"versions": {"2026-08-25": {"rows": [
        {"id": "AAA-001", "status": "check"}, {"id": "AAA-002", "status": "check"},
        {"id": "AAA-003", "status": "gap"}, {"id": "AAA-004", "status": "exempt"}]}}}
    pins = {"2026-08-25": "cd78fb38"}
    today = date(2026, 9, 11)
    base = {"wave": 1, "version": "2026-08-25", "spec_pin": "cd78fb38", "review_by": "2026-12-01",
            "clock_tier": "pin-only", "ids": ["AAA-001", "AAA-002"], "blocked": {}, "owner_tasks": ["D1-15"]}
    try:
        ev = evaluate
    except NameError as e:
        for label in ("(a) all listed ids CHECK -> rc 0", "(b) one listed id gap -> rc 1 naming it",
                      "(c) blocked non-empty without --allow-blocked -> rc 1",
                      "(c') blocked + --allow-blocked -> rc 0, excused", "(d) blocked value not a task id -> rc 1",
                      "(e) review_by past -> rc 1", "(f) spec_pin drift -> rc 1", "(g) blocked id not in ids -> rc 1"):
            case(label, False, f"no script ({e})")
        ev = None
    if ev is not None:
        rc, lines, st = ev(base, export, pins, today, allow_blocked=False, name="w.json")
        case("(a) all listed ids CHECK -> rc 0", rc == 0 and st["check"] == 2 and st["blocked"] == 0, (rc, lines, st))
        rc, lines, st = ev({**base, "ids": ["AAA-001", "AAA-003"]}, export, pins, today, allow_blocked=False, name="w.json")
        case("(b) one listed id gap -> rc 1 naming it", rc == 1 and any("AAA-003" in l and "gap" in l for l in lines), (rc, lines))
        bl = {**base, "ids": ["AAA-001", "AAA-003"], "blocked": {"AAA-003": "D3-28: golden lacks the seam"}}
        rc, lines, st = ev(bl, export, pins, today, allow_blocked=False, name="w.json")
        case("(c) blocked non-empty without --allow-blocked -> rc 1", rc == 1 and any("blocked" in l for l in lines), (rc, lines))
        rc, lines, st = ev(bl, export, pins, today, allow_blocked=True, name="w.json")
        case("(c') blocked + --allow-blocked -> rc 0, excused", rc == 0 and st["blocked"] == 1 and st["check"] == 1, (rc, lines, st))
        rc, lines, st = ev({**bl, "blocked": {"AAA-003": "someone will fix it"}}, export, pins, today, allow_blocked=True, name="w.json")
        case("(d) blocked value not a task id -> rc 1", rc == 1 and any("task id" in l for l in lines), (rc, lines))
        rc, lines, st = ev({**base, "review_by": "2026-09-01"}, export, pins, today, allow_blocked=False, name="w.json")
        case("(e) review_by past -> rc 1", rc == 1 and any("expired" in l for l in lines), (rc, lines))
        rc, lines, st = ev({**base, "spec_pin": "deadbeef"}, export, pins, today, allow_blocked=False, name="w.json")
        case("(f) spec_pin drift -> rc 1", rc == 1 and any("spec_pin" in l for l in lines), (rc, lines))
        rc, lines, st = ev({**base, "blocked": {"AAA-009": "D1-15: not listed"}}, export, pins, today, allow_blocked=True, name="w.json")
        case("(g) blocked id not in ids -> rc 1", rc == 1 and any("AAA-009" in l for l in lines), (rc, lines))
        # (h) an exempt id is not CHECK: the wave promised a check, not an exemption
        rc, lines, st = ev({**base, "ids": ["AAA-004"]}, export, pins, today, allow_blocked=False, name="w.json")
        case("(h) exempt listed id -> rc 1 (exempt is not CHECK)", rc == 1, (rc, lines))
    # (i) every committed wave file is a clocked register entry
    reg = json.load(open(os.path.join(HERE, "expiry_registers.json")))
    registered = {r["file"] for r in reg["registers"]}
    files = sorted(glob.glob(os.path.join(HERE, "wave*_targets_*.json")))
    rels = [os.path.relpath(f, ROOT) for f in files]
    missing = [r for r in rels if r not in registered]
    case("(i) every coverage/wave*_targets_*.json registered in expiry_registers.json",
         bool(files) and not missing, f"files={rels} missing={missing}")
    # decision 49: the tool that performs a read is the tool that records it, so a
    # `last_reread` beside the clock hands cannot drift from what was actually run. The
    # horizon is measured from that record (validate_expiry_clocks), so stamping is what
    # moves `review_by`; the record keeps the pin, the counts and this tool's name.
    import tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        _f = os.path.join(_td, "w.json")
        json.dump(base, open(_f, "w"), indent=1)
        _rb = stamp(_f, {"check": 2, "n": 2, "blocked": 0}, "cd78fb38", today=today, findings=0)
        _d = json.load(open(_f))
        _rr = _d.get("last_reread") or {}
        case("(s) --stamp records the read and moves review_by 90 d from it, keeping the "
             "pin, the counts and the tool",
             _rb == "2026-12-10" and _d["review_by"] == "2026-12-10"
             and _rr.get("date") == "2026-09-11" and _rr.get("spec_pin") == "cd78fb38"
             and _rr.get("ids_check") == 2 and _rr.get("ids") == 2 and _rr.get("blocked") == 0
             and "check_targets.py" in str(_rr.get("tool")) and list(_d)[-1] != "last_reread",
             json.dumps(_d)[:260])
        # and a read that FAILED must not be allowed to move the clock
        json.dump(base, open(_f, "w"), indent=1)
        _before = json.load(open(_f))["review_by"]
        _rb2 = stamp(_f, {"check": 1, "n": 2, "blocked": 0}, "cd78fb38", today=today, findings=1,
                     refuse=True)
        # the stamp rewrites the whole file, and wave1_targets_0825.json carries a real
        # section sign in `_about`: a writer with a fixed ensure_ascii reformatted it over
        # punctuation. This is the case that sees that, which the (s) fixture cannot.
        _u = os.path.join(_td, "utf8.json")
        _d0 = {**base, "_about": "Wave 1 (PLAN-v3 \u00a72.3) \u2014 the committed ids"}
        with open(_u, "w", encoding="utf-8") as _fh:
            json.dump(_d0, _fh, indent=1, ensure_ascii=False); _fh.write("\n")
        stamp(_u, {"check": 2, "n": 2, "blocked": 0}, "cd78fb38", today=today)
        _raw = open(_u, encoding="utf-8").read()
        case("(s3) --stamp preserves the file's own encoding, so a real section sign and em "
             "dash stay real",
             "\u00a7" in _raw and "\u2014" in _raw and "\\u00a7" not in _raw, _raw[:120])
        case("(s2) a read with findings does NOT move the clock",
             _rb2 is None and json.load(open(_f))["review_by"] == _before,
             f"{_rb2} / {json.load(open(_f))['review_by']}")

    print(f"\nwave-targets selftest: {'PASS' if not bad else f'FAIL ({bad} case(s))'}")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="wave target gate (D1-14)")
    ap.add_argument("files", nargs="*", help="wave target files")
    ap.add_argument("--export", help="coverage export JSON (default: a fresh matrix export)")
    ap.add_argument("--allow-blocked", action="store_true", help="mid-wave: excuse ids named in `blocked`")
    ap.add_argument("--today", help="ISO date override")
    ap.add_argument("--stamp", action="store_true",
                    help="record this read as `last_reread` and re-clock (decision 49); refuses on a finding")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.files:
        ap.print_usage(); return 2
    try:
        return run(a.files, a.export, a.allow_blocked, a.today, a.stamp)
    except NameError as e:
        print(f"wave-targets: FAIL — no gate yet ({e})"); return 1


if __name__ == "__main__":
    sys.exit(main())
