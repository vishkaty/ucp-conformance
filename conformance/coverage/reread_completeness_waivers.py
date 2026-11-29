#!/usr/bin/env python3
"""
reread_completeness_waivers.py — re-READ the register-completeness waivers at their pins.

The waiver register is how the coverage denominator is PROVEN complete: every mandatory
keyword in the pinned prose is a register row or is waived here with a class and a reason.
So a waiver is load bearing, and it carries a 90 day pin-only clock. When that clock comes
due the honest move is a re-read, never a re-date (decision 23 / 49).

This asks the machine its own question first, importing the gate's own predicates rather
than restating them (the lesson from reread_basis_queue, whose first version restated two
predicates and reported seven false findings):

  every class   `validate_waiver` still passes, the file still exists at the pin, and the
                CITED LINE still carries a mandatory keyword. That last one is not gated
                anywhere: `verify_register_completeness` checks the file exists, not that
                the line still says anything, so a waiver whose line no longer carries a
                keyword waives nothing while still counting as a reconciliation.
  duplicate     the named row exists at this version (the gate resolves that) AND its own
                quote carries a mandatory keyword, so the row it defers to is itself a
                mandatory row rather than an advisory one.
  out-of-scope-transport
                the waived file is a file of the transport named, so the structural reason
                matches the structure. A transport waiver on a file that is not that
                transport's is a reason that does not fit its subject.
  non-normative / spec-authoring / schema-enforced
                reported as JUDGEMENT: these rest on reading the prose, and this tool says
                so rather than passing them silently. `--judge` lists them for a reader.

What it cannot do is re-derive a class judgement, and it does not pretend to: it separates
the part a machine settles from the part a person reads, and `--stamp` records both counts.

    python3 conformance/coverage/reread_completeness_waivers.py [--due YYYY-MM-DD]
    python3 conformance/coverage/reread_completeness_waivers.py --due 2026-12-07 --stamp
    python3 conformance/coverage/reread_completeness_waivers.py --judge
    python3 conformance/coverage/reread_completeness_waivers.py --selftest
"""
import argparse
import importlib.util
import json
import os
import sys
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.dirname(HERE)
ROOT = os.path.dirname(CONF)
sys.path.insert(0, CONF)
from common.keywords import MANDATORY, KW_RE        # noqa: E402
from common.spec_versions import VERSION_TREE       # noqa: E402
from common.jsonform import dump_like               # noqa: E402

WAIVERS = os.path.join(CONF, "coverage", "register_completeness_waivers.json")
VENDOR = os.path.join(CONF, ".vendor")
HORIZON_DAYS = 90                                   # pin-only tier
JUDGEMENT_CLASSES = ("non-normative", "spec-authoring", "schema-enforced")


def _gate():
    path = os.path.join(CONF, "selfcheck", "verify_register_completeness.py")
    spec = importlib.util.spec_from_file_location("vrc", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE = _gate()


def spec_lines(version, rel):
    f = os.path.join(VENDOR, VERSION_TREE.get(version, "ucp"), rel)
    if not os.path.exists(f):
        return None
    with open(f, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()


def register_keywords():
    """{(version, id): keyword} over the committed register.

    Mandatory-ness here is the row's `keyword` FIELD and never an inference from its quote.
    A first version of this check read the quote, and reported NEG-005 and SIG-013 at
    2026-04-08 as deferring a MUST to a non-mandatory row: both carry keyword MUST with a
    TABLE quote, which is exactly why they sit in the normative_basis review queue. 1383
    rows carry a basis saying where the mandatory force lives, and for 283 of them it is a
    schema and for 4 a table, so a quote with no keyword is ordinary, not suspicious.
    """
    out = {}
    req = os.path.join(CONF, "requirements")
    for ver in sorted(os.listdir(req)):
        vdir = os.path.join(req, ver)
        if not (os.path.isdir(vdir) and ver.startswith("20")):
            continue
        for name in sorted(os.listdir(vdir)):
            if not name.endswith(".json") or name.startswith("_"):
                continue
            try:
                with open(os.path.join(vdir, name), encoding="utf-8") as fh:
                    doc = json.load(fh)
            except ValueError:
                continue
            for r in doc.get("rows", []):
                if isinstance(r, dict) and r.get("id"):
                    out.setdefault((ver, r["id"]), r.get("keyword"))
    return out


def reread_waiver(w, keywords):
    """(verdict, detail) for one waiver. verdict is 'ok', 'judgement' or 'finding'."""
    errs = GATE.validate_waiver(w)
    if errs:
        return "finding", "; ".join(errs)
    ver, rel, line = w.get("version"), w.get("file"), w.get("line")
    lines = spec_lines(ver, rel)
    if lines is None:
        return "finding", f"{rel} is absent from the vendored tree at {ver}"
    if not isinstance(line, int) or not (1 <= line <= len(lines)):
        return "finding", f"line {line!r} is out of range (the file has {len(lines)})"
    if not KW_RE.search(lines[line - 1].replace("**", "")):
        return "finding", (f"no mandatory keyword on line {line} at the pin: "
                           f"{lines[line - 1].strip()[:80]!r} — this waiver waives nothing")
    cls = w.get("class")
    if cls == "duplicate":
        import re as _re
        named = [t for t in _re.split(r"[\s,;/]+", str(w.get("duplicate_of")))
                 if GATE.ROW_ID_RE.match(t)]
        weak = [t for t in named if keywords.get((ver, t)) not in MANDATORY]
        if weak:
            return "finding", (f"duplicate_of names {weak}, whose own `keyword` at {ver} is "
                               f"{[keywords.get((ver, t)) for t in weak]} and not mandatory — "
                               f"deferring a MUST to a row that is not itself a MUST reconciles "
                               f"nothing")
        return "ok", f"defers to {named} at {ver}, each a mandatory row"
    if cls == "out-of-scope-transport":
        transport = str(w.get("transport") or "")
        if transport and transport not in rel:
            return "finding", (f"transport {transport!r} is not in the waived path {rel!r} — the "
                               f"structural reason does not match the file it is given for")
        return "ok", f"a {transport} transport file, out of scope structurally"
    if cls in JUDGEMENT_CLASSES:
        return "judgement", f"class {cls} rests on reading the prose at {rel}:{line}"
    return "ok", f"class {cls}"


def run(due=None, do_stamp=False, judge=False, today=None, note=None):
    today = today or date.today()
    with open(WAIVERS, encoding="utf-8") as fh:
        doc = json.load(fh)
    keywords = register_keywords()
    sel = [w for w in doc["waivers"]
           if not w.get("_retired") and w.get("review_by")
           and (due is None or w.get("review_by") == due)]
    counts = {"ok": 0, "judgement": 0, "finding": 0}
    findings, judged = [], []
    for w in sel:
        verdict, detail = reread_waiver(w, keywords)
        counts[verdict] += 1
        tag = f"{w['version']} {w['file']}:{w.get('line')} [{w.get('class')}]"
        if verdict == "finding":
            findings.append((tag, detail))
        elif verdict == "judgement":
            judged.append((tag, detail, (w.get("reason") or "")[:160]))
    scope = f"due {due}" if due else "all clocked"
    print(f"completeness waivers, {scope}: {len(sel)} re-read at their pins — "
          f"{counts['ok']} settled mechanically, {counts['judgement']} left to judgement, "
          f"{counts['finding']} findings")
    for tag, detail in findings:
        print(f"  FINDING {tag}: {detail}")
    if judge:
        for tag, detail, reason in judged:
            print(f"  judge  {tag}: {reason}")
    if do_stamp:
        if findings:
            print("  NOT stamped: a waiver that fails its own re-read is not re-clocked")
            return 1
        if due is None:
            print("  NOT stamped: --stamp needs --due, so a read of one wave cannot re-clock another")
            return 1
        new_rb = (today + timedelta(days=HORIZON_DAYS)).isoformat()
        n = 0
        for w in doc["waivers"]:
            if w.get("review_by") == due and not w.get("_retired"):
                w["review_by"] = new_rb
                # per entry, because the clock is per entry: the generic gate reads
                # `last_reread` beside the hands it is anchoring. The reading itself, which
                # is prose and belongs in ONE place, goes in `_reread_notes` at the top of
                # the file rather than being copied onto every row it covers.
                w["last_reread"] = {"date": today.isoformat(), "spec_pin": w.get("spec_pin"),
                                    "findings": 0,
                                    "tool": "conformance/coverage/reread_completeness_waivers.py"}
                n += 1
        if note:
            doc.setdefault("_reread_notes", []).append(
                {"date": today.isoformat(), "due_wave": due, "waivers": n,
                 "settled_mechanically": counts["ok"], "left_to_judgement": counts["judgement"],
                 "note": note})
        dump_like(WAIVERS, doc)
        print(f"  stamped {n} waivers: review_by -> {new_rb} "
              f"({counts['judgement']} of them recorded as judgement, not machine settled)")
    return 1 if findings else 0


def selftest():
    bad = 0

    def case(label, ok, detail=""):
        nonlocal bad
        print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"  <-- {detail}"))
        bad += 0 if ok else 1

    V = "2026-04-08"
    # CART-003 is a real row at this version whose real keyword is SHOULD, so the "defers to
    # a row that is not a MUST" case fails for ITS OWN reason. A made-up id failed earlier
    # inside the gate's own duplicate_of resolution instead, which left the check unkilled.
    keywords = {(V, "PAY-036"): "MUST", (V, "CART-003"): "SHOULD"}
    real = {"version": V, "file": "docs/specification/ap2-mandates.md", "line": 282,
            "class": "duplicate", "duplicate_of": "PAY-036",
            "reason": "Step-1 restatement of the platform-verifies-signature obligation captured by PAY-036."}
    cases = [
        (dict(real), "ok", "a real duplicate waiver still reads as settled"),
        (dict(real, line=3), "finding", "a line with no mandatory keyword at the pin is caught"),
        (dict(real, line=999999), "finding", "a line past the end of the file is caught"),
        (dict(real, file="docs/specification/nope.md"), "finding", "a file absent at the pin is caught"),
        (dict(real, duplicate_of="CART-003"), "finding",
         "deferring a MUST to a row whose own keyword is SHOULD is caught"),
        (dict(real, reason="too thin"), "finding", "the gate's own thin-reason rule still applies"),
        (dict(real, **{"class": "out-of-scope-transport", "transport": "mcp"}), "finding",
         "a transport reason given for a file of another transport is caught"),
        ({"version": "2026-01-23", "file": "docs/specification/checkout-mcp.md", "line": 78,
          "class": "out-of-scope-transport", "transport": "mcp",
          "reason": "the MCP transport binding, whose obligations bind the MCP client wrapper."},
         "ok", "a transport waiver on that transport's own file settles"),
        ({"version": "2026-01-23", "file": "docs/specification/checkout-mcp.md", "line": 78,
          "class": "out-of-scope-transport", "transport": "carrier-pigeon",
          "reason": "a transport outside the closed vocabulary the gate accepts, so it is caught."},
         "finding", "a transport outside the closed vocabulary is caught by the gate rule"),
        (dict(real, **{"class": "non-normative"}), "judgement",
         "a prose class is reported as judgement, never as settled"),
    ]
    for w, want, why in cases:
        got, detail = reread_waiver(w, keywords)
        case(why + f" -> {got}", got == want, f"wanted {want}: {detail}")

    print(f"\nreread_completeness_waivers selftest: {'PASS' if not bad else f'FAIL ({bad} case(s))'}")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="re-read the completeness waivers at their pins")
    ap.add_argument("--due", help="only waivers with this review_by")
    ap.add_argument("--stamp", action="store_true", help="record the read and re-clock (needs --due)")
    ap.add_argument("--judge", action="store_true", help="list the waivers left to judgement")
    ap.add_argument("--today", help="ISO date override")
    ap.add_argument("--note-file", help="a file whose text is recorded as this read's finding note")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    note = None
    if a.note_file:
        with open(a.note_file, encoding="utf-8") as fh:
            note = " ".join(fh.read().split())
    return run(a.due, a.stamp, a.judge,
               date.fromisoformat(a.today) if a.today else None, note)


if __name__ == "__main__":
    sys.exit(main())
