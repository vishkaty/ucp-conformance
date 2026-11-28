#!/usr/bin/env python3
"""Re-READ a normative_basis_review_queue against its spec pin, row by row.

Why this exists. The queue is an EXEMPTION register: it is the only thing that
makes a null `normative_basis` acceptable to the `register` gate, so it carries a
90 day `pin-only` clock (decision 23 / D2-19). When that clock comes due the
honest move is a re-read, never a re-date, and for a pin-only clock the re-read
is well defined: nothing upstream moves under the queue, so what must be
re-established is that every row still EARNS its exemption at that pin.

It asks the machine its own question. The predicate that put a row in the queue
is `assign_normative_basis.classify()` returning None, and the predicate that
keeps its quote honest is `verify_register.check_row()`; both are imported here
rather than restated. A first version of this tool restated them, and its own
contiguous-quote matcher reported seven false findings against the SIG table
rows, whose quotes splice a table row to the footnote carrying its mandatory
force across an `...` elision that the real gate handles and my copy did not. A
second implementation of a predicate is a second answer to the same question.

What a re-read establishes, per row:
  1. the row is still in the register at this version and still mandatory
  2. `classify()` still returns None, so it is still unclassifiable mechanically
  3. its quote is still verbatim in the vendored tree at the pin
  4. no adjudication has since landed for it (one that had, should have filled
     the row and taken it out of the queue)

Anything else is a FINDING: that row wants ruling or re-classing, not re-clocking.

A clean re-read is what licenses the next 90 days, so --stamp performs both acts at
once and refuses to perform either when a row no longer earns its exemption:

    python3 conformance/requirements/tools/reread_basis_queue.py <version> [<version> ...]  # read and report
    python3 conformance/requirements/tools/reread_basis_queue.py <version> --stamp          # ... and re-clock
    python3 conformance/requirements/tools/reread_basis_queue.py --selftest
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent               # conformance/requirements/tools
CONF = HERE.parents[1]                                      # conformance
ROOT = CONF.parent                                          # repo root
sys.path.insert(0, str(CONF))

from common.keywords import MANDATORY  # noqa: E402
from common.spec_versions import VERSION_TREE  # noqa: E402


def _load(name, path):
  spec = importlib.util.spec_from_file_location(name, path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


ASSIGN = _load("assign_normative_basis", HERE / "assign_normative_basis.py")
VERIFY = _load("verify_register", CONF / "selfcheck" / "verify_register.py")

FATAL_QUOTE = ("FILE_MISSING", "QUOTE_NOT_FOUND")


def lock_commit(version):
  """The commit SOURCES.lock.json pins for `version`, or None."""
  doc = json.loads((CONF / "SOURCES.lock.json").read_text())
  found = []

  def walk(node):
    if isinstance(node, dict):
      for key, value in node.items():
        if key == version and isinstance(value, dict) and "commit" in value:
          found.append(value["commit"])
        walk(value)
    elif isinstance(node, list):
      for item in node:
        walk(item)

  walk(doc)
  return found[0] if found else None


def register_rows(version):
  """{id: row} for every row of every register file at `version`."""
  rows = {}
  for path in sorted((CONF / "requirements" / version).glob("*.json")):
    if path.name.startswith("_"):
      continue
    try:
      doc = json.loads(path.read_text())
    except ValueError:
      continue
    for row in doc.get("rows", []):
      if isinstance(row, dict) and "id" in row:
        rows.setdefault(row["id"], row)
  return rows


def fenced_map(version):
  """{rel_path: {fenced line numbers}} over the vendored tree at `version`."""
  tree = CONF / ".vendor" / VERSION_TREE.get(version, "ucp")
  out = {}
  if not tree.exists():
    return out
  for path in tree.rglob("*.md"):
    out[str(path.relative_to(tree))] = ASSIGN.fenced_lines_of(path)
  return out


def reread_row(row, fenced, ucp_dir, adjudicated):
  """(verdict, detail) for one queued row, re-read at the pin."""
  rid = row.get("id")
  if row.get("keyword") not in MANDATORY:
    return "FINDING", f"keyword {row.get('keyword')!r} is not mandatory, so the row needs no basis and no exemption"
  if row.get("normative_basis") is not None:
    return "FINDING", f"the row now carries normative_basis {row['normative_basis']!r}, so it should have left the queue"
  if rid in adjudicated:
    return "FINDING", f"adjudicated as {adjudicated[rid]!r}; the ruling should have filled the row and emptied this slot"
  status, detail = VERIFY.check_row(row, ucp_dir=ucp_dir)
  if status in FATAL_QUOTE:
    return "FINDING", f"quote no longer verifiable at the pin ({status}: {detail})"
  basis = ASSIGN.classify(row, fenced)
  if basis is not None:
    return "FINDING", f"now classifies mechanically as `{basis}`, so it is no longer a queue row"
  note = "still unclassifiable at the pin; exemption stands"
  if status != "OK":
    note += f" (quote {status}: {detail})"
  return "QUEUED", note


HORIZON_DAYS = 90


def stamp(path, pin, rows_reread, today=None):
    """Record the re-read on the queue file and re-clock it. Returns the new review_by.

    `queue` is rewritten last so the file bytes move only where they must, matching what
    assign_normative_basis.queue_doc writes; a regeneration then carries the record forward.
    """
    import datetime
    today = today or datetime.date.today()
    doc = json.loads(path.read_text())
    queue = doc.pop("queue")
    doc["last_reread"] = {"date": today.isoformat(), "spec_pin": pin,
                          "rows_reread": rows_reread, "findings": 0,
                          "tool": "conformance/requirements/tools/reread_basis_queue.py"}
    review_by = (today + datetime.timedelta(days=HORIZON_DAYS)).isoformat()
    doc["review_by"] = review_by
    doc["queue"] = queue
    # ASSIGN.dump_like writes the document back in the exact (indent, ensure_ascii) form
    # the file already uses, which is not cosmetic: one of the four queues carries its em
    # dashes as real UTF-8 and the rest carry them escaped, so normalizing either way churns
    # a 500 line artifact and its bundle copy over punctuation.
    ASSIGN.dump_like(str(path), doc)
    return review_by


def run_version(version, verbose=False, do_stamp=False):
  """(rc, lines) for one version's queue."""
  out = []
  path = CONF / "requirements" / version / "normative_basis_review_queue.json"
  if not path.exists():
    return 0, [f"queue {version}: absent, nothing to re-read"]
  doc = json.loads(path.read_text())
  pin, lock = doc.get("spec_pin"), lock_commit(version)
  entries = doc.get("queue", [])
  drift = not (pin and lock and (lock.startswith(pin) or pin.startswith(lock)))
  out.append(f"queue {version}: {len(entries)} rows, review_by {doc.get('review_by')}, "
             f"pin {pin}, lock {str(lock)[:8]}, {'PIN DRIFT' if drift else 'pin matches'}")
  if drift:
    out.append("  a drifted pin is not a re-read question: the rows must be re-judged against the new pin")
    return 1, out
  rows = register_rows(version)
  fenced = fenced_map(version)
  ucp_dir = VERSION_TREE.get(version, "ucp")
  adj, _ = ASSIGN.load_adjudications()
  adjudicated = {i: e["basis"] for (v, i), e in adj.items() if v == version}
  findings, queued = [], []
  for entry in entries:
    rid = entry["id"]
    row = rows.get(rid)
    if row is None:
      findings.append((rid, "no register row carries this id at this version"))
      continue
    verdict, detail = reread_row(row, fenced, ucp_dir, adjudicated)
    (findings if verdict == "FINDING" else queued).append((rid, detail))
  out.append(f"  re-read at {pin}: {len(queued)} rows still earn the exemption, {len(findings)} findings")
  for rid, detail in findings:
    out.append(f"  FINDING {rid}: {detail}")
  if verbose:
    for rid, detail in queued:
      out.append(f"  ok {rid}: {detail}")
  if do_stamp:
    if findings:
      out.append("  NOT stamped: a queue with findings has not been re-read, it has been read and "
                 "found wrong; rule or re-class those rows first")
      return 1, out
    new_rb = stamp(path, pin, len(queued))
    out.append(f"  stamped: last_reread at {pin} over {len(queued)} rows, review_by -> {new_rb}")
  return (1 if findings else 0), out


def main(argv):
  if "--selftest" in argv:
    return selftest()
  versions = [a for a in argv[1:] if not a.startswith("-")]
  if not versions:
    print(__doc__)
    return 2
  rc = 0
  for version in versions:
    code, lines = run_version(version, verbose="--verbose" in argv,
                              do_stamp="--stamp" in argv)
    rc = rc or code
    print("\n".join(lines))
  return rc


def selftest():
  """Plant each verdict. The elliptical table row is the case the first
  implementation got wrong on real data, so it is pinned here."""
  fenced = fenced_map("2026-04-08")
  elliptical = {
      "id": "SIG-012", "keyword": "MUST", "normative_basis": None,
      "source": "ucp:docs/specification/signatures.md#L172",
      "quote": "| `Content-Digest`  | Request/Response | Cond.*   | SHA-256 hash of "
               "request/response body |\n...\n\\* Required when request/response has a body",
  }
  cases = [
      (dict(elliptical), {}, "QUEUED",
       "a table row quoted across an ... elision still earns its exemption"),
      (dict(elliptical, keyword="SHOULD"), {}, "FINDING", "a non-mandatory keyword is caught"),
      (dict(elliptical, normative_basis="table"), {}, "FINDING", "a row that already has a basis is caught"),
      (dict(elliptical), {"SIG-012": "table"}, "FINDING", "an adjudication that landed is caught"),
      (dict(elliptical, quote="the platform **MUST** send the entire cart resource",
            source="ucp:docs/specification/cart.md#L176"), {}, "FINDING",
       "a quote carrying a keyword now classifies as `sentence`"),
      (dict(elliptical, quote="this sentence appears nowhere in the specification"), {}, "FINDING",
       "a quote that has drifted off the pin is caught"),
      (dict(elliptical, source="ucp:docs/specification/nope.md#L1"), {}, "FINDING",
       "a cited file absent from the vendored tree is caught"),
  ]
  bad = 0
  total = len(cases) + 3
  for row, adjudicated, want, why in cases:
    got, detail = reread_row(row, fenced, "ucp", adjudicated)
    ok = got == want
    bad += 0 if ok else 1
    print(f"  {'OK' if ok else 'XX'} {why}: {got}" + ("" if ok else f" (wanted {want}) [{detail}]"))

  # stamping is the act that moves the clock, so it is checked on a real file: the record
  # lands, review_by moves exactly 90 days from the re-read, and `queue` stays the last key
  # so a regeneration (which also writes it last) produces no spurious diff.
  import datetime
  import tempfile
  with tempfile.TemporaryDirectory() as td:
    path = pathlib.Path(td) / "q.json"
    path.write_text(json.dumps({"_about": "A", "version": "2026-04-08", "spec_pin": "a25a4a24",
                                "review_by": "2026-12-04", "clock_tier": "pin-only",
                                "converts_when": "D2-11b", "queue": [{"id": "X"}, {"id": "Y"}]},
                               indent=1) + "\n")
    today = datetime.date(2026, 11, 28)
    got_rb = stamp(path, "a25a4a24", 2, today=today)
    doc = json.loads(path.read_text())
    rr = doc.get("last_reread") or {}
    ok = (got_rb == "2027-02-26" and doc["review_by"] == "2027-02-26" and
          rr.get("date") == "2026-11-28" and rr.get("spec_pin") == "a25a4a24" and
          rr.get("rows_reread") == 2 and list(doc)[-1] == "queue" and
          doc["queue"] == [{"id": "X"}, {"id": "Y"}])
    bad += 0 if ok else 1
    print(f"  {'OK' if ok else 'XX'} --stamp records the re-read, moves review_by exactly 90 d "
          f"from it, and keeps `queue` last" + ("" if ok else f" [{json.dumps(doc)[:240]}]"))

  # A stamp rewrites the whole file, so it must write it back the way it was written: one of
  # the four committed queues carries its em dashes as real UTF-8 and the other three carry
  # them escaped, and a stamp that normalized either way churned a 500-line artifact and its
  # bundle copy for nothing. The repo already solved this once, in
  # assign_normative_basis.dump_like, which detects a file's own (indent, ensure_ascii) pair.
  with tempfile.TemporaryDirectory() as td:
    path = pathlib.Path(td) / "utf8.json"
    doc0 = {"_about": "an em dash \u2014 kept as itself", "version": "2026-01-23",
            "spec_pin": "dcf7eac7", "review_by": "2027-02-10", "clock_tier": "pin-only",
            "converts_when": "D2-11b", "queue": [{"id": "X", "note": "dash \u2014 here"}]}
    path.write_text(json.dumps(doc0, indent=1, ensure_ascii=False) + "\n")
    stamp(path, "dcf7eac7", 1, today=datetime.date(2026, 11, 28))
    raw = path.read_text()
    ok = "\u2014" in raw and "\\u2014" not in raw and raw.count("\u2014") == 2
    bad += 0 if ok else 1
    print(f"  {'OK' if ok else 'XX'} --stamp preserves the file's own encoding, leaving a real "
          f"em dash real" + ("" if ok else f" [{raw[:200]!r}]"))

    # and the mirror, because one direction is not the property: the three queues written with
    # ensure_ascii=True must keep their escapes, or a stamp churns them instead.
    esc = pathlib.Path(td) / "ascii.json"
    esc.write_text(json.dumps(doc0, indent=1) + "\n")
    stamp(esc, "dcf7eac7", 1, today=datetime.date(2026, 11, 28))
    raw = esc.read_text()
    ok = "\\u2014" in raw and "\u2014" not in raw
    bad += 0 if ok else 1
    print(f"  {'OK' if ok else 'XX'} --stamp leaves an escaped em dash escaped"
          + ("" if ok else f" [{raw[:200]!r}]"))

  print(f"\nreread_basis_queue selftest: {'PASS' if not bad else f'FAIL ({bad} of {total})'}")
  return 1 if bad else 0


if __name__ == "__main__":
  sys.exit(main(sys.argv))
