#!/usr/bin/env python3
"""
validate_expiry_clocks.py — the expiry-clock gate (P-2 / PLAN-v3 §2.4, task D2-04).

Every entry of every register listed in conformance/coverage/expiry_registers.json
(exemptions, agent exemptions, completeness waivers and scope exclusions, schema-census
and fenced-hit rulings, agent-lane overrides, site claims; retirements carry
`clock: none`) must carry TWO clock hands:
  review_by  — an ISO date; FAIL when it is in the past (the entry's truth was reviewed
               for a horizon and the horizon ended), WARN inside the last 14 days;
  spec_pin   — the 8-hex commit of the pinned spec the entry was reviewed against (a
               `{version: pin}` map when the entry spans versions with different pins);
               FAIL on drift from SOURCES.lock.json (a re-pin invalidates every review
               made against the old pin, mechanically — nobody has to remember).
Missing either hand is `missing-clock`. Findings name the entry as `<file> <path>`.

Usage:
  python3 conformance/selfcheck/validate_expiry_clocks.py            # the gate
  ... --today 2027-01-01                                            # clock override
  ... --lock PATH                                                   # alternate lock (drift proof)
  ... --selftest                                                    # hermetic kill-tests
"""
import argparse, json, os, pathlib, sys
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CONF = os.path.join(ROOT, "conformance")
sys.path.insert(0, CONF)
sys.path.insert(0, os.path.join(CONF, "coverage"))
from common.spec_versions import VERSIONS  # noqa: E402

REGISTERS = os.path.join(CONF, "coverage", "expiry_registers.json")
LOCK = os.path.join(CONF, "SOURCES.lock.json")
WARN_DAYS = 14
# Two-tier horizon (decision 23, D2-19): `moving` = the entry's truth depends on moving
# upstream state (pins, goldens, external tools: known_issues, cross-checker allowlist,
# known_sdk_drops, known_tag_moves, expected_skips_*, external divergences) -> 30 days;
# `pin-only` = truth depends only on the spec pin (exemptions, waivers/scope, rulings,
# agent overrides, wave files) -> 90 days. An entry's review_by may not sit further out
# than its tier's horizon (`horizon-exceeded`); an entry with no tier (its own or its
# register's) is `missing-tier`.
HORIZON_DAYS = {"moving": 30, "pin-only": 90}
# Cliff guard: no single expiry date may hold more than this share of all clocked
# entries — seed dates are staggered by register and by entry so expiry is a trickle.
CLIFF_MAX_SHARE = 0.25


# ----------------------------------------------------------------------------- data

def load_registers(path=REGISTERS):
    return json.load(open(path))


def lock_pins(path=LOCK):
    """{version: 8-hex commit} from SOURCES.lock.json."""
    d = json.load(open(path))
    return {v: (i.get("commit") or "")[:8] for v, i in d.get("spec", {}).get("versions", {}).items()}


def note_only(e, need=None):
    """True when `e` is commentary rather than a clocked claim: every key `_`-prefixed
    (a `_note` object, or a RETIRED entry replaced in place by a tombstone), or, when
    `need` is given, an object lacking that key. The retire-in-place rule exists because
    review_signoffs.json sample ids name register_completeness_waivers.json BY LIST
    INDEX: dd84fb4 deleted waivers[38] on 2026-10-27 and silently re-pointed 13 sampled
    ids at entries no human had read. Shared with verify_register_completeness so one
    definition decides what a tombstone is."""
    if not isinstance(e, dict):
        return False
    if all(k.startswith("_") for k in e):
        return True
    return bool(need) and need not in e


def entry_identity(reg, path, entry):
    """A position-INDEPENDENT identity for one entry of a list-shaped register, or None
    when the register declares no `identity` or the entry is not a dict.

    An entry path like `waivers[38]` is an ORDINAL, and an ordinal is not an identity:
    dd84fb4 deleted waivers[38] on 2026-10-27 and shifted every later index, so 13
    recorded review_signoffs sample ids silently resolved to entries no human had read.
    No gate could see it, because an index always resolves to SOMETHING. A register that
    declares `identity` (a list of field names) can instead be addressed by what the
    entry IS, and verify_review_signoffs then refuses a bare ordinal for it.

    The fields chosen name WHICH obligation an entry is about, never what it says about
    it, so correcting a reason does not invalidate a recorded sample while a shift does.
    List values join with `+`; the rendered identity must be unique within its list,
    which validate_completeness_matcher asserts for the waiver register."""
    fields = (reg or {}).get("identity")
    if not fields or not isinstance(entry, dict):
        return None
    parts = []
    for f in fields:
        v = entry.get(f)
        parts.append("+".join(map(str, v)) if isinstance(v, list) else str(v))
    return " ".join(parts)


def iter_entries(reg, doc):
    """Yield (path, entry) for one register's entry-path over its loaded document.
    Paths:  `$.*`        every value of an id-keyed dict, `_`-prefixed keys skipped;
                         a list value yields one entry per element as `<id>[i]`
            `$.key[*]`   every element of the list under `key`
            `$`          the document itself is the ONE clocked entry (D1-10: the
                         expected_skips_<golden>.json files carry their clock at the root)
    Note-only entries (every key `_`-prefixed, e.g. a scratch `_note` object) are
    skipped — they are commentary, not clocked claims; so is any entry lacking the
    register's `entry_requires` key (site_claims: an object without `text` is not a
    claim, whatever else it carries)."""
    spec = reg["entries"]
    need = reg.get("entry_requires")

    def is_note(e):
        return note_only(e, need)
    if spec == "$":
        if not is_note(doc):
            yield "$", doc
    elif spec == "$.*":
        for k, v in doc.items():
            if k.startswith("_"):
                continue
            if isinstance(v, list):
                for i, e in enumerate(v):
                    if not is_note(e):
                        yield f"{k}[{i}]", e
            elif not is_note(v):
                yield k, v
    elif spec.startswith("$.") and spec.endswith("[*]"):
        key = spec[2:-3]
        for i, e in enumerate(doc.get(key) or []):
            if not is_note(e):
                yield f"{key}[{i}]", e
    else:
        raise ValueError(f"unsupported entries path {spec!r} in register {reg.get('name')}")


def entry_versions(reg, entry, versions=VERSIONS):
    """The spec versions an entry's truth is pinned to, per the register's scope rule."""
    scope = reg.get("scope", "versions")
    if scope == "none":
        return []
    if scope == "all":
        return list(versions)
    if scope == "version":
        v = entry.get("version")
        return [v] if v else []
    if scope == "versions":
        return list(entry.get("versions") or [])
    raise ValueError(f"unsupported scope {scope!r} in register {reg.get('name')}")


def entry_tier(reg, entry):
    """The entry's clock tier: its own `clock_tier`, else the register's; None when
    neither is set or the value is not a known tier."""
    t = entry.get("clock_tier") or reg.get("clock_tier")
    return t if t in HORIZON_DAYS else None


def _parse_date(s):
    try:
        return date.fromisoformat(s)
    except Exception:                                   # noqa: BLE001 — a bad date is a finding
        return None


def evaluate(registers, load, pins, today, versions=VERSIONS):
    """Pure: registers (list of register dicts), load(file)->doc, pins {version: 8-hex},
    today (date) -> findings [{kind, register, entry, detail}]. Kinds:
      expired · pin-drift · missing-clock · expiring-soon (warn only)."""
    findings = []

    def add(kind, reg, path, detail):
        findings.append({"kind": kind, "register": reg["name"],
                         "entry": f"{os.path.basename(reg['file'])} {path}", "detail": detail})

    for reg in registers:
        if reg.get("clock") == "none":
            continue
        doc = load(reg["file"])
        if doc is None:
            findings.append({"kind": "missing-clock", "register": reg["name"],
                             "entry": os.path.basename(reg["file"]), "detail": "register file unreadable"})
            continue
        for path, e in iter_entries(reg, doc):
            if not isinstance(e, dict):
                add("missing-clock", reg, path, "entry is not an object")
                continue
            vers = entry_versions(reg, e, versions)
            rb = e.get("review_by")
            pin = e.get("spec_pin")
            missing = []
            if not rb:
                missing.append("review_by")
            if vers and not pin:
                missing.append("spec_pin")
            if missing:
                add("missing-clock", reg, path, "no " + "/".join(missing))
                continue
            d = _parse_date(rb)
            if d is None:
                add("missing-clock", reg, path, f"review_by {rb!r} is not an ISO date")
                continue
            if d < today:
                add("expired", reg, path, f"review_by {rb} < today {today.isoformat()}")
            elif (d - today).days <= WARN_DAYS:
                add("expiring-soon", reg, path, f"review_by {rb} in {(d - today).days} d")
            tier = entry_tier(reg, e)
            if tier is None:
                add("missing-tier", reg, path,
                    f"clock_tier {e.get('clock_tier') or reg.get('clock_tier')!r} is not moving|pin-only")
            else:
                # decision 49: the horizon runs from the recorded re-read when there is one.
                # Anchored on today it could not tell a review from an edit, because
                # `review_by = today + 90` satisfies it by construction; anchored on a record
                # that names its pin and its date, moving `review_by` means claiming a read.
                anchor, why = today, "today"
                rr = e.get("last_reread") if isinstance(e, dict) else None
                demanded = bool(reg.get("requires_reread_evidence"))
                if isinstance(rr, dict):
                    rd = _parse_date(rr.get("date"))
                    if rd is None:
                        add("missing-reread", reg, path,
                            f"`last_reread.date` {rr.get('date')!r} is not an ISO date")
                    else:
                        anchor, why = rd, f"the re-read of {rd.isoformat()}"
                    rp = rr.get("spec_pin")
                    for v in vers:
                        want = pins.get(v)
                        have = rp.get(v) if isinstance(rp, dict) else rp
                        if want and have and str(have)[:8] != str(want)[:8]:
                            add("reread-pin-drift", reg, path,
                                f"{v}: `last_reread.spec_pin` {have} != lock {want} — that read "
                                f"was taken against other text; re-read at this pin")
                elif demanded:
                    add("missing-reread", reg, path,
                        f"no `last_reread` record, so review_by {rb} rests on an edit rather than "
                        f"a review (decision 49); record the read that licenses it")
                if (d - anchor).days > HORIZON_DAYS[tier]:
                    add("horizon-exceeded", reg, path,
                        f"{tier} horizon is {HORIZON_DAYS[tier]} d, review_by {rb} is "
                        f"{(d - anchor).days} d past {why}")
            for v in vers:
                want = pins.get(v)
                have = pin.get(v) if isinstance(pin, dict) else pin
                if want is None:
                    add("pin-drift", reg, path, f"version {v} is not pinned in the lock")
                elif have != want:
                    add("pin-drift", reg, path, f"{v}: spec_pin {have} != lock {want}")
    return findings


def expiry_histogram(registers, load):
    """{review_by: count} over every clocked entry (tiers included in `_tiers`)."""
    hist, tiers = {}, {}
    for reg in registers:
        if reg.get("clock") == "none":
            continue
        doc = load(reg["file"])
        if doc is None:
            continue
        for _, e in iter_entries(reg, doc):
            if not isinstance(e, dict) or not e.get("review_by"):
                continue
            hist[e["review_by"]] = hist.get(e["review_by"], 0) + 1
            t = entry_tier(reg, e) or "?"
            tiers[t] = tiers.get(t, 0) + 1
    hist["_tiers"] = tiers
    return hist


def cliff_share(hist):
    """The largest share of entries expiring on one date (0.0 when empty)."""
    counts = [v for k, v in hist.items() if not k.startswith("_")]
    return (max(counts) / sum(counts)) if counts else 0.0


def _repo_loader(root=ROOT):
    def load(rel):
        try:
            return json.load(open(os.path.join(root, rel)))
        except Exception:                               # noqa: BLE001 — reported as a finding
            return None
    return load


def unregistered_clocks(registers, scan, clocks=("review_by",)):
    """Files carrying an expiry clock that no register walks (D5-14).

    `evaluate` only ever sees files named in expiry_registers.json, so a clock added
    to the tree without a register is invisible: the gate prints `0 expired` while an
    expired date sits in the repo. conformance/ci/replay_mode.json was exactly that,
    expired 2026-10-10 and unseen.

    SCOPE, stated honestly: this sees only a clock at the ROOT of a file. The dominant
    register shape is `$.x[*]`, so a clock nested inside entries is still invisible here.
    It closes the instance and the root-level class, NOT the whole class. Widening it is
    a separate change, because the files it would newly surface need per-file entry paths
    and can cascade pin-drift findings.
    """
    covered = {reg["file"] for reg in registers}
    out = []
    for rel, doc in scan():
        if not isinstance(doc, dict) or rel in covered:
            continue
        hit = next((c for c in clocks if c in doc), None)
        if hit is not None:
            out.append({"kind": "unregistered-clock", "entry": rel,
                        "detail": f"carries {hit} {doc[hit]!r} but no register in "
                                  f"expiry_registers.json walks it"})
    return out


def _repo_clock_scan(root=ROOT, subdir="conformance"):
    def scan():
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, subdir)):
            dirnames[:] = [d for d in dirnames if d not in (".vendor", "__pycache__")]
            for fn in sorted(filenames):
                if not fn.endswith(".json"):
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    doc = json.load(open(full))
                except Exception:               # noqa: BLE001 — unparseable is not a clock
                    continue
                yield os.path.relpath(full, root), doc
    return scan


def summarize(findings, n_entries, extra="", hist=None):
    c = {}
    for f in findings:
        c[f["kind"]] = c.get(f["kind"], 0) + 1
    if hist is not None:
        t = hist.get("_tiers", {})
        extra += (f" · moving {t.get('moving', 0)} ({HORIZON_DAYS['moving']} d)"
                  f" · pin-only {t.get('pin-only', 0)} ({HORIZON_DAYS['pin-only']} d)"
                  f" · max same-day expiry {round(100 * cliff_share(hist))}%")
    line = (f"expiry-clocks: {n_entries} entries" + extra +
            f" · {c.get('expired', 0)} expired · {c.get('pin-drift', 0)} pin-drift")
    if hist is not None:
        return line + f" · {c.get('missing-tier', 0)} missing-tier"
    return (line + f" · {c.get('missing-clock', 0)} missing-clock"
            + f" · {c.get('unregistered-clock', 0)} unregistered")


def count_entries(registers, load):
    n = 0
    for reg in registers:
        doc = load(reg["file"])
        if doc is not None:
            n += sum(1 for _ in iter_entries(reg, doc))
    return n


def default_today(now=None):
  """The gate's default clock, in UTC, because CI runs in UTC and this machine does not.

  `date.today()` is LOCAL. From 19:00 EST the CI day is already tomorrow, so a clock
  whose review_by is "today" here is EXPIRED there. That is how 7bfb904 passed a full
  local preflight on 2026-12-06 and redded CI minutes later on two scope exclusions
  dated that day. `now` is injectable so the selftest can pin a moment where the local
  and UTC dates differ; without that the test could only pass by accident of the hour.
  """
  return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()

def main(argv=None):
    ap = argparse.ArgumentParser(description="expiry-clock gate")
    ap.add_argument("--today", help="ISO date override (default: today in UTC, as CI sees it)")
    ap.add_argument("--lock", default=LOCK, help="alternate SOURCES.lock.json (re-pin proof)")
    ap.add_argument("--registers", default=REGISTERS)
    ap.add_argument("--histogram", action="store_true",
                    help="tier counts + the largest same-day expiry share; FAIL above 25%%")
    a = ap.parse_args(argv)
    today = date.fromisoformat(a.today) if a.today else default_today()
    regs = load_registers(a.registers)["registers"]
    load = _repo_loader()
    findings = evaluate(regs, load, lock_pins(a.lock), today)
    findings += unregistered_clocks(regs, _repo_clock_scan())
    hard = [f for f in findings if f["kind"] != "expiring-soon"]
    for f in findings:
        mark = "!" if f["kind"] == "expiring-soon" else "✗"
        print(f"  {mark} {f['kind']:<16} {f['entry']}: {f['detail']}")
    hist = expiry_histogram(regs, load) if a.histogram else None
    if hist is not None:
        for d, n in sorted((k, v) for k, v in hist.items() if not k.startswith("_")):
            print(f"    {d}: {n}")
        if cliff_share(hist) > CLIFF_MAX_SHARE:
            print(f"  ✗ cliff: {round(100 * cliff_share(hist))}% of entries expire on one date "
                  f"(max {round(100 * CLIFF_MAX_SHARE)}%) — re-stamp with a stagger")
            hard.append({"kind": "cliff"})
    print(summarize(findings, count_entries(regs, load), hist=hist))
    return 1 if hard else 0


def selftest():
    """Kill-tests (hermetic: synthetic registers/docs/lock, no repo I/O)."""
    today = date(2026, 9, 10)
    pins = {"2026-04-08": "a2d8bf0b", "2026-08-25": "cd78fb38"}
    regs = [{"name": "waivers", "file": "w.json", "entries": "$.waivers[*]",
             "scope": "version", "clock": "review_by", "clock_tier": "pin-only"},
            {"name": "retirements", "file": "r.json", "entries": "$.retirements[*]",
             "scope": "versions", "clock": "none"}]
    docs = {"w.json": {"waivers": [
                {"version": "2026-08-25", "review_by": "2026-09-09", "spec_pin": "cd78fb38"},   # (a)
                {"version": "2026-04-08", "review_by": "2026-12-01", "spec_pin": "deadbeef"},   # (b)
                {"version": "2026-08-25"},                                                      # (c)
                {"version": "2026-08-25", "review_by": "2026-12-01", "spec_pin": "cd78fb38"}]}, # clean
            "r.json": {"retirements": [{"versions": ["2026-04-08"]}]}}                          # (d)
    bad = 0

    def case(label, ok, detail=""):
        nonlocal bad
        print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"  <-- {detail}"))
        bad += 0 if ok else 1

    f = evaluate(regs, docs.get, pins, today)
    by = {}
    for x in f:
        by.setdefault(x["entry"], []).append(x["kind"])
    case("(a) review_by yesterday -> expired", by.get("w.json waivers[0]") == ["expired"], by)
    case("(b) spec_pin deadbeef -> pin-drift", by.get("w.json waivers[1]") == ["pin-drift"], by)
    case("(c) no clock hands -> missing-clock", by.get("w.json waivers[2]") == ["missing-clock"], by)
    case("(d) clock: none register -> no finding", "r.json retirements[0]" not in by, by)
    case("clean entry -> no finding", "w.json waivers[3]" not in by, by)
    # (m) a RETIRED entry replaced IN PLACE by a note-only tombstone is commentary, not a
    # clocked claim: no finding, and it still OCCUPIES its index so no later sample id
    # shifts (dd84fb4 deleted waivers[38] on 2026-10-27 and re-pointed 13 sampled ids).
    # The skip is narrow on purpose: one live key and it is a claim again.
    regs_m = [{"name": "tomb", "file": "t.json", "entries": "$.waivers[*]", "scope": "version",
               "clock": "review_by", "clock_tier": "pin-only"}]
    docs_m = {"t.json": {"waivers": [
        {"_retired": "2026-04-08 overview.md:307", "_on": "2026-11-19", "_why": "rowed"},  # tombstone
        {"version": "2026-08-25", "review_by": "2027-01-10", "spec_pin": "cd78fb38"},      # live, clean
        {"_retired": "x", "line": 5}]}}                                                    # smuggler
    paths_m = [p for p, _ in iter_entries(regs_m[0], docs_m["t.json"])]
    fm = evaluate(regs_m, docs_m.get, pins, today)
    by_m = {x["entry"] for x in fm}
    case("(m) note-only tombstone is skipped but KEEPS its index",
         paths_m == ["waivers[1]", "waivers[2]"], paths_m)
    case("(m) a skipped tombstone raises no finding",
         "t.json waivers[0]" not in by_m, sorted(by_m))
    case("(m) an entry with one live key is NOT commentary (missing-clock)",
         "t.json waivers[2]" in by_m, sorted(by_m))
    # (k) D1-10: a root-clocked register (`entries: "$"`) is ONE entry — expired reds, clean is quiet
    regs_k = [{"name": "expected_skips.x", "file": "x.json", "entries": "$", "scope": "version",
               "clock": "review_by", "clock_tier": "moving"}]
    fk = evaluate(regs_k, {"x.json": {"golden": "x", "version": "2026-08-25", "spec_pin": "cd78fb38",
                                      "review_by": "2026-09-09", "expected_skips": {"a": "needs-config"}}}.get, pins, today)
    case("(k) root-clocked register (`$`) expired -> exactly one expired finding",
         [x["kind"] for x in fk] == ["expired"] and fk[0]["entry"] == "x.json $", fk)
    fk2 = evaluate(regs_k, {"x.json": {"golden": "x", "version": "2026-08-25", "spec_pin": "cd78fb38",
                                       "review_by": "2026-10-01", "expected_skips": {}}}.get, pins, today)
    case("(k') root-clocked register clean -> no finding", fk2 == [], fk2)
    fk3 = evaluate(regs_k, {"x.json": {"golden": "x", "version": "2026-08-25", "spec_pin": "deadbeef",
                                       "review_by": "2026-10-01", "expected_skips": {}}}.get, pins, today)
    case("(k'') root-clocked register spec_pin drift -> pin-drift", [x["kind"] for x in fk3] == ["pin-drift"], fk3)
    # (u) the default clock is UTC, not local. Pinned at a moment where the two differ:
    # 2026-12-07 23:30 UTC is 18:30 EST on 2026-12-07, but 2026-12-08 00:30 CET. The
    # gate must read the UTC date whatever the host zone, or a local green means nothing.
    # (u0) THE CALL SITE, not just the helper. The three injected cases below pass with
    # `today = ... else date.today()` restored at the call site, because none of them
    # exercises `now=None` and none binds main() to default_today. So the control that
    # actually matters is static: no local-date call may survive anywhere in this module
    # outside this selftest. That kills both a call-site revert and a helper body that
    # falls back to date.today() when `now` is None.
    import ast as _ast
    _tree = _ast.parse(pathlib.Path(__file__).read_text())
    _local = []
    for _node in _ast.walk(_tree):
        if isinstance(_node, _ast.FunctionDef) and _node.name == "selftest":
            continue
        if isinstance(_node, _ast.Call) and isinstance(_node.func, _ast.Attribute) \
           and _node.func.attr == "today" and isinstance(_node.func.value, _ast.Name) \
           and _node.func.value.id == "date":
            _local.append(_node.lineno)
    _sel = next((n for n in _ast.walk(_tree)
                 if isinstance(n, _ast.FunctionDef) and n.name == "selftest"), None)
    _lo, _hi = ((_sel.lineno, max(getattr(x, 'lineno', 0) for x in _ast.walk(_sel)))
                if _sel else (0, 0))
    _local = [n for n in _local if not (_lo <= n <= _hi)]
    case("(u0) no date.today() CALL survives outside the selftest", _local == [], _local)
    _utc_eve = datetime(2026, 12, 7, 23, 30, tzinfo=timezone.utc)
    case("(u) default_today() reads the UTC date at 23:30 UTC",
         default_today(_utc_eve) == date(2026, 12, 7), default_today(_utc_eve))
    _past_mid = datetime(2026, 12, 8, 0, 30, tzinfo=timezone.utc)
    case("(u') and rolls at UTC midnight, not local midnight",
         default_today(_past_mid) == date(2026, 12, 8), default_today(_past_mid))
    from datetime import timezone as _tz
    _est = datetime(2026, 12, 8, 0, 30, tzinfo=timezone.utc).astimezone(
        _tz(timedelta(hours=-5)))
    case("(u'') a UTC moment expressed in EST still gives the UTC date",
         default_today(_est) == date(2026, 12, 8), (str(_est), default_today(_est)))
    f2 = evaluate(regs, docs.get, pins, date(2026, 1, 1))
    case("(e) --today override: 2026-01-01 sees no expiry",
         not any(x["kind"] == "expired" for x in f2), [x["kind"] for x in f2])
    # (f) the seed batch is a sign-off WITH a recorded >=10% sample, or it is invalid
    from verify_review_signoffs import seed_batch_errors
    seed_ok = {"batch": "expiry-clock-seed-2026-09", "date": "2026-09-10", "reviewer": "x",
               "spec_reverified": True, "notes": "n" * 40,
               "sample": {"seed": 1, "of": 30, "size": 3, "ids": ["a", "b", "c"],
                          "human_review": {"status": "recorded", "by": "owner", "on": "2026-09-10"}}}
    seed_none = {k: v for k, v in seed_ok.items() if k != "sample"}
    seed_thin = {**seed_ok, "sample": {**seed_ok["sample"], "size": 2, "ids": ["a", "b"]}}
    case("(f) seed batch without a sample -> red", bool(seed_batch_errors(seed_none, today)))
    case("(f') seed batch sample < 10% -> red", bool(seed_batch_errors(seed_thin, today)))
    case("(f'') seed batch with a recorded >=10% sample -> clean",
         not seed_batch_errors(seed_ok, today), seed_batch_errors(seed_ok, today))

    # ---- F5 G5: a frozen sample.ids can be hollowed out by a register retirement
    # seed_batch_errors checks `size == len(ids)` and `size >= ceil(0.10 * of)`, but `ids`
    # is frozen text and nothing resolved the entries it names. D2-08 retired
    # agent_lane_overrides.json (two registers, 42 clocked entries) and took two SAMPLED
    # entries with it, so the re-readable sample fell from 34/336 (10.1%) to 32/336 (9.52%)
    # — under its own 10% floor — while this gate stayed green, because 34 == len(ids) and
    # 34 >= 34 both still held against entries that no longer exist.
    # Every sample.ids entry must now RESOLVE against its register; one that does not is a
    # failure naming the missing id, unless the batch carries a documented substitution.
    try:
        from verify_review_signoffs import sample_resolution_errors
    except ImportError as e:
        sample_resolution_errors = None
        print(f"  ✗ (g) sample_resolution_errors not importable: {e}")
        bad += 1
    if sample_resolution_errors is not None:
        LIVE = {"w.json waivers[1]", "w.json waivers[2]", "w.json waivers[3]",
                "e.json AAA-001", "e.json AAA-002"}
        resolver = LIVE.__contains__
        base = {"batch": "seed-g", "reviewer": "x", "date": "2026-09-10",
                "sample": {"seed": 1, "of": 30, "size": 3,
                           "ids": ["w.json waivers[1]", "w.json waivers[2]", "e.json AAA-001"],
                           "human_review": {"status": "recorded", "by": "o", "on": "2026-09-10"}}}
        REASON = ("D2-08 retired the register this entry lived in; the stamped entries left "
                  "the population with it.")

        def smp(**kw):
            return {**base, "sample": {**base["sample"], **kw}}

        clean = sample_resolution_errors(base, resolver, today)
        case("(g) every sampled entry resolves -> clean", clean == [], clean)

        gone = smp(ids=["w.json waivers[1]", "agent_lane_overrides.json agent_extra[13]",
                        "e.json AAA-001"])
        e = sample_resolution_errors(gone, resolver, today)
        case("(g') a sampled entry that no longer resolves -> red, NAMING the missing id",
             bool(e) and any("agent_lane_overrides.json agent_extra[13]" in m for m in e), e)

        subbed = smp(ids=gone["sample"]["ids"],
                     substitutions=[{"retired": "agent_lane_overrides.json agent_extra[13]",
                                     "replaced_by": "w.json waivers[3]",
                                     "reason": REASON, "on": "2026-09-30"}])
        e = sample_resolution_errors(subbed, resolver, today)
        case("(g'') a documented substitution with a resolvable replacement -> clean", e == [], e)

        live_sub = smp(substitutions=[{"retired": "w.json waivers[1]",
                                       "replaced_by": "w.json waivers[3]",
                                       "reason": REASON, "on": "2026-09-30"}])
        e = sample_resolution_errors(live_sub, resolver, today)
        case("(g3) a substitution for an entry that STILL resolves -> red (a substitution "
             "may not be pre-armed against a live entry)",
             bool(e) and any("w.json waivers[1]" in m for m in e), e)

        orphan = smp(ids=gone["sample"]["ids"],
                     substitutions=[{"retired": "w.json waivers[99]",
                                     "replaced_by": "w.json waivers[3]",
                                     "reason": REASON, "on": "2026-09-30"}])
        e = sample_resolution_errors(orphan, resolver, today)
        case("(g4) a substitution whose `retired` is not in sample.ids -> red",
             bool(e) and any("waivers[99]" in m for m in e), e)

        thin = smp(ids=gone["sample"]["ids"],
                   substitutions=[{"retired": "agent_lane_overrides.json agent_extra[13]",
                                   "replaced_by": "w.json waivers[3]",
                                   "reason": "gone", "on": "2026-09-30"}])
        e = sample_resolution_errors(thin, resolver, today)
        case("(g5) a substitution with a thin reason -> red", bool(e), e)

        baddate = smp(ids=gone["sample"]["ids"],
                      substitutions=[{"retired": "agent_lane_overrides.json agent_extra[13]",
                                      "replaced_by": "w.json waivers[3]",
                                      "reason": REASON, "on": "last tuesday"}])
        e = sample_resolution_errors(baddate, resolver, today)
        case("(g6) a substitution with a non-ISO `on` -> red", bool(e), e)

        # the FLOOR on the re-readable sample: this is the 9.52% case. 3 of 30 is exactly
        # 10%; lose one entry with no replacement and no population accounting and the
        # readable sample is 2/30 = 6.7%, under the floor, and must red.
        withdrawn = smp(ids=gone["sample"]["ids"],
                        substitutions=[{"retired": "agent_lane_overrides.json agent_extra[13]",
                                        "replaced_by": None,
                                        "reason": REASON, "on": "2026-09-30"}])
        e = sample_resolution_errors(withdrawn, resolver, today)
        case("(g7) an entry withdrawn with no replacement drops the re-readable sample "
             "under its 10% floor -> red", bool(e) and any("floor" in m or "10%" in m for m in e), e)

        # ...unless the retirement is accounted for on BOTH sides: the entries that left the
        # stamped population with it shrink the denominator too (2/20 = 10%).
        accounted = smp(ids=gone["sample"]["ids"],
                        substitutions=[{"retired": "agent_lane_overrides.json agent_extra[13]",
                                        "replaced_by": None, "population_retired": 10,
                                        "reason": REASON, "on": "2026-09-30"}])
        e = sample_resolution_errors(accounted, resolver, today)
        case("(g8) ...unless `population_retired` accounts for the entries the retirement "
             "took out of the denominator too -> clean", e == [], e)

        # a `population_retired` alongside a replacement double-counts: red
        both = smp(ids=gone["sample"]["ids"],
                   substitutions=[{"retired": "agent_lane_overrides.json agent_extra[13]",
                                   "replaced_by": "w.json waivers[3]", "population_retired": 10,
                                   "reason": REASON, "on": "2026-09-30"}])
        e = sample_resolution_errors(both, resolver, today)
        case("(g9) `population_retired` together with a replacement -> red (the entry did "
             "not leave the population; it was replaced)", bool(e), e)

        # and the REAL committed sign-offs: every sampled entry of every batch resolves
        import os as _os
        real = []
        _sf = _os.path.join(ROOT, "conformance", "coverage", "review_signoffs.json")
        for s in json.load(open(_sf)).get("signoffs", []):
            if isinstance(s.get("sample"), dict):
                real += [f"{s.get('batch')}: {m}" for m in sample_resolution_errors(s, None)]
        case("(g10) every sampled entry of every committed sign-off batch resolves against "
             "its register", real == [], real[:6])

        # (g11) An ORDINAL sample id is not an identity. dd84fb4 deleted waivers[38] on
        # 2026-10-27 and shifted every later index, so 13 recorded sample ids resolved to
        # entries no human had read, and no gate could see it because an index always
        # resolves to SOMETHING. A register that declares `identity` therefore refuses a
        # bare ordinal and resolves a content addressed id instead.
        try:
            from verify_review_signoffs import default_sample_resolver as _dsr
        except ImportError as e:                                          # noqa: BLE001
            print(f"  ✗ (g11) default_sample_resolver not importable: {e}")
            bad += 1
        else:
            _r = _dsr()
            W = "register_completeness_waivers.json"
            _regs = json.load(open(_os.path.join(ROOT, "conformance", "coverage",
                                                 "expiry_registers.json")))["registers"]
            _wspec = [x for x in _regs if x.get("file", "").endswith("register_completeness_waivers.json")
                      and x.get("entries") == "$.waivers[*]"]
            case("(g11) the waiver register declares an `identity`",
                 bool(_wspec) and bool(_wspec[0].get("identity")),
                 _wspec[0] if _wspec else None)
            _doc = json.load(open(_os.path.join(ROOT, "conformance", "coverage",
                                                "register_completeness_waivers.json")))
            _live = [(i, e) for i, e in enumerate(_doc["waivers"]) if not note_only(e)]
            _i, _e = _live[0]
            _fields = (_wspec[0].get("identity") or []) if _wspec else []
            _key = " ".join("+".join(map(str, _e[f])) if isinstance(_e.get(f), list) else str(_e.get(f))
                            for f in _fields)
            case("(g11) a bare ordinal id is REFUSED for a register that declares an identity",
                 _r(f"{W} waivers[{_i}]") is False, f"waivers[{_i}]")
            case("(g11) the content addressed id for the same entry RESOLVES",
                 _r(f"{W} waivers[{_key}]") is True, f"waivers[{_key}]")
            case("(g11) a content addressed id for an entry that does not exist does NOT resolve",
                 _r(f"{W} waivers[2026-04-08 docs/specification/nope.md 1]") is False)
            case("(g11) an id-keyed register entry still resolves (unchanged)",
                 _r("exemptions.json OVR-011") is True)

    # ---- D2-19: two-tier horizon (decision 23) + cliff detection
    regs2 = [{"name": "ki", "file": "k.json", "entries": "$.rows[*]", "scope": "version",
              "clock": "review_by"}]                                   # no register-level tier
    docs2 = {"k.json": {"rows": [
        {"version": "2026-08-25", "review_by": "2026-10-01", "spec_pin": "cd78fb38"},                       # (g) no tier
        {"version": "2026-08-25", "review_by": "2026-10-11", "spec_pin": "cd78fb38", "clock_tier": "moving"},   # (h) 31 d
        {"version": "2026-08-25", "review_by": "2026-10-10", "spec_pin": "cd78fb38", "clock_tier": "moving"},   # 30 d ok
        {"version": "2026-08-25", "review_by": "2026-12-10", "spec_pin": "cd78fb38", "clock_tier": "pin-only"}, # 91 d
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": "cd78fb38", "clock_tier": "pin-only"}, # 90 d ok
        {"version": "2026-08-25", "review_by": "2026-10-01", "spec_pin": "cd78fb38", "clock_tier": "sideways"}]}}  # bad tier
    f3 = evaluate(regs2, docs2.get, pins, today)
    by3 = {}
    for x in f3:
        by3.setdefault(x["entry"], []).append(x["kind"])
    case("(g) entry without clock_tier (register has none) -> missing-tier",
         by3.get("k.json rows[0]") == ["missing-tier"], by3)
    case("(h) moving entry with review_by 31 d out -> horizon-exceeded",
         by3.get("k.json rows[1]") == ["horizon-exceeded"], by3)
    case("(h2) moving entry at exactly 30 d -> clean", "k.json rows[2]" not in by3, by3)
    case("(h3) pin-only entry 91 d out -> horizon-exceeded",
         by3.get("k.json rows[3]") == ["horizon-exceeded"], by3)
    case("(h4) pin-only entry at exactly 90 d -> clean", "k.json rows[4]" not in by3, by3)
    case("unknown tier -> missing-tier", by3.get("k.json rows[5]") == ["missing-tier"], by3)
    # decision 49: the horizon is measured FROM a recorded re-read where one exists, and a
    # register may DEMAND one. Measuring from today is what let a re-date pass as a re-read:
    # `review_by = today + 90` always satisfied a horizon anchored on today, so the gate could
    # not tell a review from an edit. Where a `last_reread` sits beside the hands the horizon
    # runs from that date instead, so pushing `review_by` out means moving a record that names
    # the pin it was read at; and a register with `requires_reread_evidence` reds when the
    # record is absent or was taken at another pin.
    PIN = "cd78fb38"
    regs4 = [{"name": "w", "file": "w.json", "entries": "$.rows[*]", "scope": "version",
              "clock": "review_by", "clock_tier": "pin-only", "requires_reread_evidence": True},
             {"name": "o", "file": "o.json", "entries": "$.rows[*]", "scope": "version",
              "clock": "review_by", "clock_tier": "pin-only"}]
    read_old = {"date": "2026-06-01", "spec_pin": PIN}            # 132 d before `today`
    read_now = {"date": today.isoformat(), "spec_pin": PIN}
    docs4 = {"w.json": {"rows": [
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": PIN},                              # 0: no record
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": PIN, "last_reread": read_old},     # 1: stale read
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": PIN, "last_reread": read_now},     # 2: clean
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": PIN,
         "last_reread": {"date": today.isoformat(), "spec_pin": "deadbeef"}},                               # 3: other pin
    ]}, "o.json": {"rows": [
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": PIN},                              # 0: no record, ok
        {"version": "2026-08-25", "review_by": "2026-12-09", "spec_pin": PIN, "last_reread": read_old},      # 1: horizon from read
    ]}}
    f4 = evaluate(regs4, docs4.get, pins, today)
    by4 = {}
    for x in f4:
        by4.setdefault(x["entry"], []).append(x["kind"])
    case("(r1) a register demanding evidence reds an entry with no `last_reread`",
         by4.get("w.json rows[0]") == ["missing-reread"], by4)
    case("(r2) a review_by beyond 90 d from the RECORDED read is horizon-exceeded, "
         "though it is inside 90 d of today",
         by4.get("w.json rows[1]") == ["horizon-exceeded"], by4)
    case("(r3) a record taken today at the right pin is clean",
         "w.json rows[2]" not in by4, by4)
    case("(r4) a record taken at another pin read other text -> reread-pin-drift",
         by4.get("w.json rows[3]") == ["reread-pin-drift"], by4)
    case("(r5) a register that does not demand evidence is unchanged when there is none",
         "o.json rows[0]" not in by4, by4)
    case("(r6) but a record it DOES carry still anchors the horizon",
         by4.get("o.json rows[1]") == ["horizon-exceeded"], by4)

    # (i) cliff: 6 of 10 entries expire on one date -> red; (j) staggered -> pass
    cliffed = [{"version": "2026-08-25", "review_by": "2026-11-01", "spec_pin": "cd78fb38", "clock_tier": "pin-only"}] * 6 + \
              [{"version": "2026-08-25", "review_by": f"2026-11-0{i}", "spec_pin": "cd78fb38", "clock_tier": "pin-only"} for i in range(2, 6)]
    staggered = [{"version": "2026-08-25", "review_by": f"2026-11-{10 + i:02d}", "spec_pin": "cd78fb38", "clock_tier": "pin-only"} for i in range(10)]
    hist_c = expiry_histogram(regs2, {"k.json": {"rows": cliffed}}.get)
    hist_s = expiry_histogram(regs2, {"k.json": {"rows": staggered}}.get)
    case("(i) 60% of entries on one expiry date -> cliff red",
         cliff_share(hist_c) == 0.6 and cliff_share(hist_c) > CLIFF_MAX_SHARE, cliff_share(hist_c))
    case("(j) staggered seed (max 10% same-day) -> cliff clean",
         cliff_share(hist_s) == 0.1 and cliff_share(hist_s) <= CLIFF_MAX_SHARE, cliff_share(hist_s))

    # (l) D5-14: a clock in the tree that NO register walks is invisible to the gate
    regs_l = [{"name": "waivers", "file": "conformance/ci/w.json", "entries": "$",
               "scope": "version", "clock": "review_by", "clock_tier": "moving"}]

    def scan_l():
        return iter([("conformance/ci/w.json", {"review_by": "2026-09-09"}),      # registered
                     ("conformance/ci/loose.json", {"review_by": "2026-09-09"}),  # NOT registered
                     ("conformance/ci/nodate.json", {"mode": "enforce"})])        # no clock

    fl = unregistered_clocks(regs_l, scan_l)
    case("(l) unregistered review_by -> flagged once, by name",
         [x["entry"] for x in fl] == ["conformance/ci/loose.json"], fl)
    case("(l\') registered file and clockless file -> no finding", len(fl) == 1, fl)

    print(f"\nexpiry-clocks selftest: {'PASS' if not bad else f'FAIL ({bad} case(s))'}")
    return 1 if bad else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(selftest())
    sys.exit(main())
