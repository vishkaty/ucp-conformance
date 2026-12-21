#!/usr/bin/env python3
"""
verify_register.py — anti-hallucination gate for the Requirements Register.

For every row in conformance/requirements/<version>/*.json, confirm that the row's
`quote` actually appears in the vendored source file at (or very near) the cited
`source` location. A row whose quote cannot be found in its source file FAILS — it
is almost certainly hallucinated or miscited and must not enter the register.

Source format:  "<repo>:<path>#L<n>"  |  "#L<n>-L<m>"  |  "#L<n>,L<m>"
Repos map to conformance/.vendor/<repo>. Quotes may concatenate snippets with "...";
each fragment is checked independently. Matching is whitespace/emphasis-insensitive.

Locality: a quote must sit within +/-6 lines of a cited line (LINE_OFF, reported). For a
row whose `normative_basis` is `definition` or `inferred` (REVIEW_BASES) the cited span
must EQUAL the span the quote occupies (SPAN_OFF, a hard failure) — those are the rows
whose MUST rests on a human sign-off re-reading that exact citation.

Exit non-zero if any row fails. Usage: verify_register.py [version ...]
"""
import json, re, sys, pathlib
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]          # repo root
REQ_DIR = ROOT / "conformance" / "requirements"
VENDOR = ROOT / "conformance" / ".vendor"
sys.path.insert(0, str(ROOT / "conformance"))
# VERSION_TREE used to be a private copy here — one of five independent lists across
# the suite (PLAN-0825 G0-b / A.4, the version-map whack-a-mole seam) — now the single
# shared source every consumer imports; see conformance/common/spec_versions.py.
from common.spec_versions import VERSION_TREE, VERSIONS  # noqa: E402
from common.keywords import MANDATORY  # noqa: E402
from common.roles import ROLES, AGENT_LANE, valid_provenance  # noqa: E402
AGENT_LOCK = ROOT / "conformance" / "agent" / "agent_denominator_lock.json"

def norm(s: str) -> str:
    s = s.replace("**", "").replace("`", "").replace("_", "")
    s = s.replace("|", " ").replace("…", "...")
    return re.sub(r"\s+", " ", s).strip().lower()

def parse_source(src: str):
    # "<repo>:<path>#<anchor>"  -> (repo, path, [line ints])
    repo_path, _, anchor = src.partition("#")
    repo, _, path = repo_path.partition(":")
    lines = [int(n) for n in re.findall(r"L(\d+)", anchor)]
    return repo, path, lines

def load_file(repo: str, path: str, ucp_dir: str = "ucp"):
    root = ucp_dir if repo == "ucp" else repo
    f = VENDOR / root / path
    if not f.exists():
        return None
    return f.read_text(encoding="utf-8", errors="replace").splitlines()

# Row statuses that FAIL the build. LINE_OFF is deliberately absent: it has always been an
# ungated WARN, and a warning nobody has to clear is exactly how two wrong anchors survived
# a machine pass (F5 G4). SPAN_OFF, its strict sibling for the rows where a human sign-off
# is load bearing, gates.
GATING_ROW_STATUSES = ("FILE_MISSING", "QUOTE_NOT_FOUND", "SPAN_OFF")
LOCALITY_WINDOW = 6


def quote_line_span(flines, quote):
    """The (first, last) 1-based file line the quote's fragments actually OCCUPY, or None
    when no fragment is long enough to locate.

    Matching is line-boundary agnostic — the whole file is flattened to one normalized
    string and a fragment covers every line its matched span overlaps — the same technique
    (and for the same reason) as verify_register_completeness.covered_lines_for: a quote
    whose "..." elision cuts mid-physical-line is still verbatim over the span it covers,
    so physical line boundaries must not decide where it sits (R13)."""
    parts, spans, pos = [], [], 0
    for idx, raw in enumerate(flines, start=1):
        nl = norm(raw)
        if not nl:
            continue
        parts.append(nl)
        spans.append((pos, pos + len(nl), idx))
        pos += len(nl) + 1
        parts.append(" ")
    flat = "".join(parts)
    occupied = set()
    for frag in re.split(r"\.\.\.|…", quote):
        nf = norm(frag)
        if len(nf) < 8:
            continue
        start = 0
        while True:
            i = flat.find(nf, start)
            if i == -1:
                break
            mstart, mend = i, i + len(nf)
            for (lstart, lend, lineno) in spans:
                if lstart < mend and lend > mstart:
                    occupied.add(lineno)
            start = i + 1
    return (min(occupied), max(occupied)) if occupied else None


def check_row(row, ucp_dir="ucp", flines=None):
    """(status, detail) for one register row. `flines` injects the source file's lines
    (hermetic tests); None loads the vendored file named by the row's `source`."""
    src = row.get("source", "")
    quote = row.get("quote", "")
    repo, path, lines = parse_source(src)
    if flines is None:
        flines = load_file(repo, path, ucp_dir)
    if flines is None:
        return ("FILE_MISSING", f"{repo}:{path}")
    nfile = norm("\n".join(flines))
    # quote may be several snippets joined by "..."
    fragments = [f for f in re.split(r"\.\.\.|…", quote) if norm(f)]
    missing = [f.strip()[:60] for f in fragments if norm(f) not in nfile]
    if missing:
        return ("QUOTE_NOT_FOUND", "; ".join(missing))
    if lines:
        # F5 G4: for a row whose `normative_basis` is in REVIEW_BASES (`definition`,
        # `inferred`) the citation is what an independent reviewer re-reads to decide
        # whether a derived MUST is a MUST at all (decision 29) — there is no quoted
        # RFC-2119 keyword doing that work — so the cited span must be the span the quote
        # OCCUPIES, exactly. The +/-6 locality window is wide enough to swallow a wrong
        # anchor whole and did: TDS-001 cited #L48 for a clause at L49-L52, SPL-004 cited
        # #L95 for a quote running to L100. Strictness goes exactly where the human
        # judgement is load bearing; every other row keeps the tolerance.
        if row.get("normative_basis") in REVIEW_BASES:
            span = quote_line_span(flines, quote)
            cited = (min(lines), max(lines))
            if span and span != cited:
                return ("SPAN_OFF",
                        f"quote occupies L{span[0]}-L{span[1]}, cited L{cited[0]}-L{cited[1]} "
                        f"— a `{row.get('normative_basis')}` row must cite the exact span its "
                        f"quote sits on (that citation is what the sign-off re-reads)")
            return ("OK", "")
        # locality: warn if the first fragment isn't within +/-LOCALITY_WINDOW of a cited line
        first = norm(fragments[0])
        hit_line = next((i + 1 for i in range(len(flines))
                         if first in norm(flines[max(0, i-1)] + " " + flines[i] +
                                          " " + (flines[i+1] if i+1 < len(flines) else ""))), None)
        if hit_line and all(abs(hit_line - L) > LOCALITY_WINDOW for L in lines):
            return ("LINE_OFF", f"quote near L{hit_line}, cited {lines}")
    return ("OK", "")

def load_version_rows(ver):
    """Every row of every register file under conformance/requirements/<ver>/."""
    rows = []
    vdir = REQ_DIR / ver
    if not vdir.is_dir():
        return rows
    for af in sorted(vdir.glob("*.json")):
        rows += json.loads(af.read_text()).get("rows", [])
    return rows


def find_dupes(rows):
    """Duplicate register rows (D2-02 / A2): sorted (id, id) pairs of rows that quote
    the SAME normalized text from the SAME `source` under the SAME `keyword`.

    The register owns each keyword sentence exactly once; two rows meeting all three
    criteria are the same obligation registered twice (CHK-056/SAE-018, DSC-006/
    DSC-029 at 2026-08-25 before A2). The criteria are deliberately ALL three:
      - same normalized quote alone is NOT a dupe (a shared sentence quoted from
        different files — the four MCP `meta` rows, the TLS rows per transport doc —
        is one obligation per document);
      - same quote + source but a different keyword is NOT a dupe (a SHOULD clause
        carved from a MUST sentence, CHK-004/CHK-005);
      - a schema `required[]` array quoted once per member (ORD-003/ORD-004) is
        excluded by requiring the quote to be prose: sources under `source/schemas`
        never pair here (one array, one row per required member, by design)."""
    from collections import defaultdict
    groups = defaultdict(list)
    for r in rows:
        src = r.get("source", "")
        if ":source/schemas/" in src or ":source/services/" in src:
            continue
        key = (norm(r.get("quote", "")), src, r.get("keyword"))
        if key[0]:
            groups[key].append(r.get("id"))
    pairs = []
    for ids in groups.values():
        ids = sorted(ids)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pairs.append((ids[i], ids[j]))
    return sorted(pairs)


def manual_mislabels(rows, check_ids):
    """Ids of rows labelled `testability: manual` that a shipped CHECK grades at this
    version. "manual" asserts no check can observe the obligation, so a CHECK on it
    is a contradiction: the row is mislabelled (decision 32; the 31 agent-CHECK rows
    at 2026-08-25 relabelled `testable` by D2-02)."""
    return sorted(r["id"] for r in rows
                  if r.get("testability") == "manual" and r.get("id") in check_ids)


# Versions where a manual-but-CHECK row FAILS the `register` gate. Decision 32
# (2026-09-10) adjudicated the 31 mislabelled rows at 2026-08-25 (relabelled
# `testable` by D2-02). The 2026-04-08 register carries 33 rows in the same
# contradiction (32 of them EXEMPT on the merchant axis as irreducibly-manual, plus
# IDL-062 GAP) — their relabel changes 04-08's published gap_by_testability and
# collides with the "never EXEMPT a testable row" rule, so it belongs to the role /
# testability pass (D2-08, W1) and the manual-row EXEMPT pass (D2-13, W2), not to a
# W0 data edit. Until then those versions REPORT (WARN) rather than fail — fail-noisy,
# never silent. Extend this tuple as each version's pass lands.
RELABEL_GATED_VERSIONS = ("2026-08-25",)


# ---------------------------------------------------------------- D2-11a: normative_basis (A6)
BASES = ("sentence", "table", "bullet", "pseudocode", "schema", "definition", "inferred")
REVIEW_BASES = ("definition", "inferred")
KW_IN_QUOTE = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in sorted(MANDATORY, key=len, reverse=True)) + r")\b")


def basis_errors(rows, ver, queued_ids, signed_ids):
    """Every mandatory row at `ver` has `normative_basis` in BASES, or sits in the
    version's normative_basis_review_queue (D2-11b's set); `sentence` requires a
    MANDATORY keyword in the quote (emphasis stripped); `definition` / `inferred` need a
    review_signoffs batch that names the (version, id) AND declares it covers
    normative_basis (decision 29: an inferred MUST is
    kept only with a written, signed-off justification)."""
    errs = []
    for r in _mandatory_at(rows, ver):
        rid, basis = r.get("id"), r.get("normative_basis")
        if basis is None:
            if rid not in queued_ids:
                errs.append(f"{rid}: mandatory row without `normative_basis` and not in normative_basis_review_queue "
                            f"(run requirements/tools/assign_normative_basis.py --apply)")
            continue
        if basis not in BASES:
            errs.append(f"{rid}: normative_basis {basis!r} not in {list(BASES)}")
            continue
        if basis == "sentence" and not KW_IN_QUOTE.search((r.get("quote") or "").replace("**", "").replace("`", "")):
            errs.append(f"{rid}: normative_basis `sentence` but no mandatory keyword in the quote (table/bullet/inferred?)")
        if basis in REVIEW_BASES and rid not in signed_ids:
            errs.append(f"{rid}: normative_basis `{basis}` without a review_signoffs batch that "
                        f"names it at {ver} AND declares `covers: [\"{BASIS_COVERAGE_TOKEN}\"]` "
                        f"(decision 29: an inferred MUST is kept only with a written, signed-off "
                        f"basis justification — a batch that did not undertake the basis "
                        f"adjudication does not license it)")
    return errs


# D2-11a: the register copy of an adjudicated basis must AGREE with the adjudication of
# record. `requirements/normative_basis_adjudications.json` is the record; the register row
# carries a `[<batch>] ` prefixed copy that assign_normative_basis.py writes (its L117).
# That tool skips any row whose basis already matches (its L109), so a justification REVISED
# in the record never reaches the register and a justification AMENDED on the register never
# reaches the record — and until this gate existed both directions were invisible. Measured
# on 2026-12-18 against 213 adjudications: 208 agreed and 5 had drifted, in two shapes.
# Record ahead of register: CHK-017 and RC-023 at 2026-08-25, revised in place. Register
# ahead of record: TDS-001 and SPL-004 at 2026-08-25, each carrying a `[2026-09-30 F5-G4]`
# anchor-correction block that the record never received — so an `--apply` run would have
# DELETED a published correction. The text is compared by suffix, not equality, because the
# prefix names whichever batch was current when the row was last written and is not history.
ADJUDICATIONS = REQ_DIR / "normative_basis_adjudications.json"
ADJ_PREFIX = re.compile(r"^\[[^\]]+\] ")


def _adjudications():
    """{(version, id): {basis, justification}} from the adjudication record."""
    if not ADJUDICATIONS.exists():
        return {}
    doc = json.loads(ADJUDICATIONS.read_text(encoding="utf-8"))
    return {(a["version"], a["id"]): a for a in doc.get("adjudications", [])}


def adjudication_drift_errors(rows, ver, adj):
    """A register row that an adjudication rules must carry that adjudication's `basis`
    and its justification text verbatim, behind a `[<batch>] ` prefix. Drift in either
    direction is a failure: the record and the published register disagree about why a
    MUST is a MUST, and a human sign-off re-reads the record while a consumer reads the
    register."""
    errs = []
    for r in _mandatory_at(rows, ver):
        a = adj.get((ver, r.get("id")))
        if not a:
            continue
        rid, rj = r.get("id"), r.get("normative_basis_justification")
        if r.get("normative_basis") != a["basis"]:
            errs.append(f"{rid}: register basis {r.get('normative_basis')!r} but the adjudication "
                        f"of record rules {a['basis']!r} (run requirements/tools/"
                        f"assign_normative_basis.py --apply)")
            continue
        if rj is None:
            errs.append(f"{rid}: adjudicated `{a['basis']}` but the register row carries no "
                        f"`normative_basis_justification` (run requirements/tools/"
                        f"assign_normative_basis.py --apply)")
            continue
        if not ADJ_PREFIX.match(rj):
            errs.append(f"{rid}: `normative_basis_justification` does not open with a "
                        f"`[<batch>] ` prefix, so the batch that ruled it is unnamed")
            continue
        if not rj.endswith(a["justification"]):
            body, rec = ADJ_PREFIX.sub("", rj, count=1), a["justification"]
            # Report the first differing offset as well as the lengths: a same-length
            # reword reports a bare +0, which says they differ and nothing about where.
            at = next((i for i, (x, y) in enumerate(zip(body, rec)) if x != y), min(len(body), len(rec)))
            errs.append(f"{rid}: the register justification and the adjudication of record "
                        f"DISAGREE ({len(body)} chars on the register, {len(rec)} in the record, "
                        f"{len(body) - len(rec):+d}; first differ at offset {at}). Decide which "
                        f"text is authoritative before running --apply: it overwrites the register "
                        f"from the record and would discard a register-only amendment")
    return errs


# B6 (W1 review V4): the normative_basis review queue is an EXEMPTION register — it is the
# only thing that makes a null `normative_basis` acceptable to this gate — so it carries the
# standard expiry clock (PLAN-v3 §7 step 8; decision 23 / D2-19 two-tier rule). Its truth
# depends only on the spec pin (the rows are quotes at a pinned commit; nothing upstream or
# external moves under it), so it is the 90-day `pin-only` tier.
BASIS_QUEUE_TIER = "pin-only"


def basis_queue_clock_errors(doc, ver, pin, today, label):
    """Clock hands on one normative_basis_review_queue.json. `doc` is the loaded file,
    `pin` the 8-hex spec commit for `ver`, `label` how the file is named in a finding.
    Returns [] when the queue's clock is live; otherwise one message per problem, each
    naming the file. An expired / pin-drifted / unclocked queue confers no exemption:
    the null-basis rows it covers become ordinary BASIS failures."""
    import datetime
    errs = []
    if not isinstance(doc, dict):
        return [f"{label}: not an object — cannot carry an expiry clock"]
    rb, sp, tier = doc.get("review_by"), doc.get("spec_pin"), doc.get("clock_tier")
    if not rb:
        errs.append(f"{label}: no `review_by` — the queue is an exemption register and must be "
                    f"clocked (decision 23, {BASIS_QUEUE_TIER} tier); register it in "
                    f"conformance/coverage/expiry_registers.json")
    if not sp:
        errs.append(f"{label}: no `spec_pin` — record the 8-hex commit the queue was derived at")
    if tier != BASIS_QUEUE_TIER:
        errs.append(f"{label}: clock_tier {tier!r} — the queue's truth depends only on the spec "
                    f"pin, so it is the {BASIS_QUEUE_TIER} (90-day) tier (decision 23)")
    if not doc.get("converts_when"):
        errs.append(f"{label}: no `converts_when` — name the task that empties the queue (D2-11b)")
    if doc.get("version") not in (None, ver):
        errs.append(f"{label}: `version` {doc.get('version')!r} is not {ver}")
    if sp and pin and str(sp)[:8] != str(pin)[:8]:
        errs.append(f"{label}: spec_pin {sp} drifted from the lock's {ver} pin {pin} — every "
                    f"queue decision was made against the old pin; re-derive the queue")
    if rb:
        try:
            d = datetime.date.fromisoformat(str(rb))
        except ValueError:
            errs.append(f"{label}: review_by {rb!r} is not an ISO date")
        else:
            if d < today:
                errs.append(f"{label}: review_by {rb} < today {today.isoformat()} — the queue "
                            f"expired; adjudicate the rows (D2-11b) or re-review and re-clock it. "
                            f"Until then a null `normative_basis` is not acceptable here.")
            errs += _reread_errors(doc, d, sp, label)
    return errs


# decision 23 says a clock is re-READ and never re-DATED, and until this nothing held that
# line: `review_by` was a free-text date, so extending the exemption another 90 days cost one
# edit and evidenced nothing. The horizon is therefore measured FROM a recorded re-read. To
# move `review_by` you must move `last_reread`, and that record states the pin it was read at,
# how many rows it covered and the tool that produced it — a claim that is checkable, and that
# reds if a row is queued afterwards without being read.
REREAD_HORIZON_DAYS = 90


def _reread_errors(doc, review_by, spec_pin, label):
    """The `last_reread` record must license the `review_by` it sits beside."""
    import datetime
    rr = doc.get("last_reread")
    if not isinstance(rr, dict):
        return [f"{label}: no `last_reread` record, so `review_by` {review_by.isoformat()} rests on "
                f"nothing — decision 23 measures the horizon from a recorded re-read, never from an "
                f"edit. Run `python3 conformance/requirements/tools/reread_basis_queue.py <version> --stamp`."]
    errs = []
    if spec_pin and str(rr.get("spec_pin", ""))[:8] != str(spec_pin)[:8]:
        errs.append(f"{label}: `last_reread.spec_pin` {rr.get('spec_pin')} is not the queue's "
                    f"{spec_pin} — a re-read at another pin read other text; re-read at this pin")
    queued = len(doc.get("queue") or [])
    if rr.get("rows_reread") != queued:
        errs.append(f"{label}: `last_reread.rows_reread` {rr.get('rows_reread')!r} does not cover the "
                    f"{queued} rows now queued — a row queued after the re-read is an unreviewed "
                    f"exemption; re-read the queue")
    try:
        read_on = datetime.date.fromisoformat(str(rr.get("date")))
    except (TypeError, ValueError):
        errs.append(f"{label}: `last_reread.date` {rr.get('date')!r} is not an ISO date")
        return errs
    horizon = read_on + datetime.timedelta(days=REREAD_HORIZON_DAYS)
    if review_by > horizon:
        errs.append(f"{label}: review_by {review_by.isoformat()} is beyond {REREAD_HORIZON_DAYS} d "
                    f"from the recorded re-read of {read_on.isoformat()} (horizon {horizon.isoformat()}) "
                    f"— that is a re-date, not a re-read (decision 23). Re-read the queue and stamp it.")
    return errs


def _pin_for(ver):
    """The lock's 8-hex spec commit for `ver` (None when the lock cannot be read)."""
    try:
        d = json.loads((ROOT / "conformance" / "SOURCES.lock.json").read_text())
        return (d["spec"]["versions"][ver]["commit"] or "")[:8] or None
    except Exception:                                        # noqa: BLE001
        return None


def _queued_basis_ids(ver):
    """Ids sitting in requirements/<ver>/normative_basis_review_queue.json — the D2-11b
    set, the only thing that makes a null `normative_basis` acceptable to this gate."""
    f = REQ_DIR / ver / "normative_basis_review_queue.json"
    if not f.exists():
        return set()
    return {q.get("id") for q in json.loads(f.read_text()).get("queue", [])}


# F5 G3: the coverage token a review_signoffs batch must DECLARE in `covers` before the
# ids it names count as normative_basis sign-offs. REVIEW_BASES (`definition`, `inferred`)
# is the one place where a human judgement, not a quoted RFC-2119 keyword, is what makes a
# MUST a MUST (decision 29), so the sign-off that licenses it has to be a sign-off ABOUT
# THE BASIS. Accepting any batch that carried a reviewer and a date and happened to name
# the id is how DSC-006 counted as basis-signed by coverage-check-0825-w1-2026-09-11 — a
# CHECK-conversion batch whose four re-derived properties are citation, kill, lane and
# strictness, and which never undertook to adjudicate a normative basis. A batch that does
# not declare this token does not cover basis, whatever else it reviewed.
BASIS_COVERAGE_TOKEN = "normative_basis"


def _signed_basis_ids(ver, doc=None):
    """Ids named at `ver` by a review_signoffs batch that is valid (reviewer + date) AND
    DECLARES `covers` containing BASIS_COVERAGE_TOKEN. `doc` is the loaded
    review_signoffs document; None reads the committed file (pass a dict to prove the
    rule hermetically)."""
    if doc is None:
        f = ROOT / "conformance" / "coverage" / "review_signoffs.json"
        if not f.exists():
            return set()
        doc = json.loads(f.read_text())
    out = set()
    for s in doc.get("signoffs", []):
        if not (s.get("reviewer") and s.get("date")):
            continue
        covers = s.get("covers") or []
        if not isinstance(covers, list) or BASIS_COVERAGE_TOKEN not in covers:
            continue
        out.update((s.get("ids") or {}).get(ver, []))
    return out


# ---------------------------------------------------------------- D2-08: roles (A4)
def _mandatory_at(rows, ver):
    return [r for r in rows if r.get("keyword") in MANDATORY
            and ver in (r.get("versions") or [ver])]


def role_errors(rows, ver, lock_ids):
    """Every mandatory row at `ver` carries `role` (ROLES) and `role_provenance` (an
    enum value or review:<batch>); the agent-denominator lock and the roles agree BOTH
    ways — a locked id must be an agent-lane role (platform|both|host), and an agent-lane
    row must be locked (else regenerate the lock deliberately: agent_matrix.py
    --snapshot-lock). Returns a list of messages (empty = clean)."""
    errs = []
    mand = _mandatory_at(rows, ver)
    ids = {r.get("id") for r in mand}
    for r in mand:
        rid, role, prov = r.get("id"), r.get("role"), r.get("role_provenance")
        if role is None:
            errs.append(f"{rid}: mandatory row without `role` (run requirements/tools/assign_roles.py --apply, then review the queue)")
            continue
        if role not in ROLES:
            errs.append(f"{rid}: role {role!r} not in {list(ROLES)}")
            continue
        if not valid_provenance(prov):
            errs.append(f"{rid}: role_provenance {prov!r} is neither an enum value nor review:<batch>")
        if rid in lock_ids and role not in AGENT_LANE:
            errs.append(f"{rid}: role {role} but the id is in the agent denominator lock at {ver} — "
                        f"re-adjudicate or regenerate the lock (agent_matrix.py --snapshot-lock)")
        if rid not in lock_ids and role in AGENT_LANE:
            errs.append(f"{rid}: role {role} (agent lane) but the id is NOT in the agent denominator lock at {ver} — "
                        f"regenerate the lock deliberately (agent_matrix.py --snapshot-lock)")
    for rid in sorted(lock_ids - ids):
        pass                                # a locked id with no mandatory row: agent_governance's business
    return errs


def queue_errors(queue, ver):
    """The review queue (requirements/<ver>/role_review_queue.json) must be empty."""
    if not queue:
        return []
    ids = [q.get("id") for q in queue]
    return [f"{ver}: role_review_queue has {len(ids)} unreviewed row(s): {ids[:12]}{' …' if len(ids) > 12 else ''} — "
            f"set role + role_provenance review:<batch> on each row and delete its queue entry"]


def lane_errors(rows, ver, agent_check_ids):
    """One-lane rule (agent side): a shipped AGENT check may grade only an agent-lane row
    (platform|both|host). An agent CHECK on a business-only / handler / spec-author row
    is a contradiction — either the row's role is wrong (it binds the platform too ->
    `both`) or the check cites the wrong id. The merchant side of the same rule lives in
    coverage_gate (merchant CHECK only on a merchant-lane row)."""
    errs = []
    for r in _mandatory_at(rows, ver):
        if r.get("id") in agent_check_ids and r.get("role") not in AGENT_LANE:
            errs.append(f"{r.get('id')}: role {r.get('role')} (not agent-lane) yet graded by an agent check at {ver} "
                        f"— re-adjudicate the role (both?) or fix the check's citation")
    return errs


def area_map_errors(area_map, register_areas, spec_capabilities):
    """requirements/<ver>/_area_capabilities.json as REGISTER DATA (RV1 #15, D2-08):
    every area present in the register is listed (null = core), and every capability
    name it maps to exists in the vendored spec at that version's pin (a typo'd name
    would silently drop a whole area from the CLI denominator — merchant.py
    applicable_areas fails closed on an unlisted area; this gate makes both failures
    visible at commit time, not at grading time)."""
    errs = []
    for area in sorted(register_areas):
        if area not in area_map:
            errs.append(f"register area {area!r} is not listed in _area_capabilities.json")
    for area, cap in sorted(area_map.items()):
        if cap is not None and cap not in spec_capabilities:
            errs.append(f"_area_capabilities.json {area!r} -> {cap!r}: capability name not found in the vendored spec")
    return errs


_CAP_RE = re.compile(r"dev\.ucp\.[a-z_]+(?:\.[a-z_]+)*")


def spec_capability_names(ucp_dir):
    """Every `dev.ucp.*` identifier mentioned in the vendored spec tree (docs/ + source/)."""
    names = set()
    for sub in ("docs", "source"):
        base = VENDOR / ucp_dir / sub
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if f.suffix in (".md", ".json", ".yaml", ".yml") and f.is_file():
                names.update(_CAP_RE.findall(f.read_text(encoding="utf-8", errors="replace")))
    return names


def _area_map_and_areas(ver):
    vdir = REQ_DIR / ver
    amap = None
    f = vdir / "_area_capabilities.json"
    if f.exists():
        amap = json.loads(f.read_text()).get("areas", {})
    areas = set()
    for af in sorted(vdir.glob("*.json")):
        if af.name.startswith("_"):
            continue
        d = json.loads(af.read_text())
        if isinstance(d, dict) and "rows" in d:
            areas.add(d.get("_area") or af.stem)
    return amap, areas


def _lock_ids(ver):
    if not AGENT_LOCK.exists():
        return set()
    return set(json.loads(AGENT_LOCK.read_text()).get("versions", {}).get(ver, []))


def _shipped_check_ids(ver):
    """Ids graded by a shipped CHECK at `ver` on the AGENT axis (agent_checks.CHECKS,
    per-check `versions` scope) — the axis whose rows were mislabelled. The merchant
    axis is matrix.py's covmap; it is not imported here (the `register` gate stays
    light), and coverage_gate separately forbids a merchant CHECK over a `manual`
    row via its own export-freshness path. Subprocess-free import, same pattern as
    agent_matrix.agent_check_ids()."""
    sys.path.insert(0, str(ROOT / "conformance" / "agent"))
    import importlib
    try:
        am = importlib.import_module("agent_matrix")
        return set(am.agent_check_ids(ver))
    except Exception as e:                       # noqa: BLE001 — surfaced, never silent
        print(f"  WARN  agent axis unavailable for the manual-relabel check: {e!r}")
        return set()


def main(argv):
    if argv and argv[0] == "--dupes":
        versions = argv[1:] or [p.name for p in sorted(REQ_DIR.iterdir()) if p.is_dir() and p.name[:2] == "20"]
        n = 0
        for ver in versions:
            pairs = find_dupes(load_version_rows(ver))
            for a, b in pairs:
                print(f"  DUPE  {ver}: {a} == {b} (same quote, source, keyword)")
            n += len(pairs)
        print(f"\nregister dupes: {n} duplicate pairs")
        return 1 if n else 0

    versions = argv or [p.name for p in sorted(REQ_DIR.iterdir())
                        if p.is_dir() and p.name[:2] == "20"]      # version dirs only (not tools/)
    total = ok = warn = fail = 0
    mislabels = 0
    role_fails = 0
    for ver in versions:
        vdir = REQ_DIR / ver
        if not vdir.is_dir():
            continue
        ucp_dir = VERSION_TREE.get(ver, "ucp")
        vrows = []
        for af in sorted(vdir.glob("*.json")):
            data = json.loads(af.read_text())
            for row in data.get("rows", []):
                vrows.append(row)
                total += 1
                status, detail = check_row(row, ucp_dir)
                if status == "OK":
                    ok += 1
                elif status not in GATING_ROW_STATUSES:          # LINE_OFF: report only
                    warn += 1
                    print(f"  WARN  {row['id']:10} {status}: {detail}")
                else:
                    fail += 1
                    print(f"  FAIL  {row['id']:10} {status}: {detail}  [{row.get('source')}]")
        # D2-02: a `manual` row graded by a shipped agent CHECK is mislabelled. GATED
        # at the versions decision 32 adjudicated (RELABEL_GATED_VERSIONS); reported
        # (WARN, rc unchanged) elsewhere — see the constant's comment.
        gated = ver in RELABEL_GATED_VERSIONS
        agent_checks = _shipped_check_ids(ver)
        for rid in manual_mislabels(vrows, agent_checks):
            mislabels += 1 if gated else 0
            print(f"  {'FAIL' if gated else 'WARN'}  {rid:10} MANUAL_BUT_CHECK: labelled "
                  f"testability=manual yet graded by agent_checks at {ver} — "
                  f"{'relabel `testable` (decision 32)' if gated else 'report-only at this version (D2-08/D2-13 pass)'}")
        # D2-08 (A4): roles — field + enum + provenance, lock consistency both ways,
        # empty review queue, agent-side one-lane rule, area map as register data.
        rerrs = role_errors(vrows, ver, _lock_ids(ver))
        qf = vdir / "role_review_queue.json"
        queue = json.loads(qf.read_text()).get("queue", []) if qf.exists() else []
        rerrs += queue_errors(queue, ver)
        rerrs += lane_errors(vrows, ver, agent_checks)
        amap, areas = _area_map_and_areas(ver)
        if amap is None:
            rerrs.append(f"{ver}: requirements/{ver}/_area_capabilities.json missing (D1-03 seeds it; D2-08 validates it)")
        else:
            rerrs += area_map_errors(amap, areas, spec_capability_names(ucp_dir))
        for e in rerrs:
            print(f"  FAIL  ROLE/AREA {ver}: {e}")
        role_fails += len(rerrs)
        # D2-11a (A6): normative_basis — enum, sentence⇒keyword, definition|inferred⇒signed,
        # null only for queued rows.
        bqf = vdir / "normative_basis_review_queue.json"
        bqdoc = json.loads(bqf.read_text()) if bqf.exists() else {}
        bqueue = _queued_basis_ids(ver)
        # B6: an expired / pin-drifted / unclocked queue confers no exemption — the clock
        # failure is reported AND the queued ids stop excusing a null normative_basis.
        qclock = basis_queue_clock_errors(bqdoc, ver, _pin_for(ver), date.today(),
                                          f"requirements/{ver}/normative_basis_review_queue.json") \
            if bqf.exists() else []
        if qclock:
            bqueue = set()
        berrs = qclock + basis_errors(vrows, ver, bqueue, _signed_basis_ids(ver)) \
            + adjudication_drift_errors(vrows, ver, _adjudications())
        for e in berrs:
            print(f"  FAIL  BASIS {ver}: {e}")
        role_fails += len(berrs)
    print(f"\nregister quote-check: {ok}/{total} verified, {warn} line-warnings, {fail} FAILED, "
          f"{mislabels} manual-but-CHECK mislabels (gated at {', '.join(RELABEL_GATED_VERSIONS)}), "
          f"{role_fails} role/area/basis failures")
    return 1 if (fail or mislabels or role_fails) else 0

def selftest():
    """D2-02 kill-tests, hermetic (synthetic rows, no vendored I/O).

    dupes fixture: two mandatory rows quoting the SAME normalized text from the
    SAME source under the SAME keyword are one duplicate pair — the register must
    own each MUST sentence once (A2). A third row with the same quote but a
    different keyword (a SHOULD clause carved from the same sentence) is NOT a
    duplicate.

    relabel fixture: a row labelled `testability: manual` whose id is graded by
    a shipped CHECK at that version is mislabelled — "manual" means no check can
    observe it, so a CHECK on it is a contradiction the `register` gate must red
    on (decision 32; the 31 agent-CHECK rows at 2026-08-25)."""
    bad = 0
    a = {"id": "ZZZ-001", "keyword": "MUST", "testability": "testable",
         "source": "ucp:docs/specification/x.md#L10-L11",
         "quote": "The platform **MUST** send\nthe entire resource."}
    b = {**a, "id": "ZZZ-002",
         "quote": "The platform MUST send the entire resource."}      # same after norm()
    c = {**a, "id": "ZZZ-003", "keyword": "SHOULD"}                   # same quote, SHOULD clause
    pairs = find_dupes([a, b, c])
    ok = pairs == [("ZZZ-001", "ZZZ-002")]
    print(f"  {'✓' if ok else '✗'} dupes fixture: {len(pairs)} duplicate pair(s) {pairs}"
          + ("" if ok else "  <-- expected exactly [('ZZZ-001', 'ZZZ-002')]"))
    bad += 0 if ok else 1

    rows = [{"id": "ZZZ-010", "keyword": "MUST", "testability": "manual"},
            {"id": "ZZZ-011", "keyword": "MUST", "testability": "manual"},
            {"id": "ZZZ-012", "keyword": "MUST", "testability": "testable"}]
    mis = manual_mislabels(rows, check_ids={"ZZZ-011", "ZZZ-012"})
    ok = mis == ["ZZZ-011"]
    print(f"  {'✓' if ok else '✗'} relabel fixture: manual-but-CHECK rows = {mis}"
          + ("" if ok else "  <-- expected ['ZZZ-011']"))
    bad += 0 if ok else 1

    bad += _selftest_roles()
    bad += _selftest_normative_basis()
    bad += _selftest_adjudication_drift()
    bad += _selftest_basis_signoff_declaration()
    bad += _selftest_review_basis_span()

    print(f"\nverify_register selftest: {'PASS' if not bad else f'FAIL ({bad} case(s))'}")
    return 1 if bad else 0


def _selftest_adjudication_drift():
    """D2-11a: the register copy of an adjudicated basis must agree with the adjudication
    of record, in BOTH directions. Hermetic. The four arms are the four ways the copy can
    disagree; the two pass cases are an agreeing row and a row no adjudication rules.
    Found by test on 2026-12-18, when 5 of 213 adjudicated rows had drifted with every
    gate green: 2 because the record was revised in place and the register never got it,
    2 because a 2026-09-30 anchor correction was appended to the register and the record
    never got it, and 1 from that session's own rehome."""
    bad = 0
    V = "2026-08-25"
    def case(name, ok, detail=""):
        print(f"  {'✓' if ok else '✗'} drift: {name}" + ("" if ok else f"  <-- {detail}"))
        return 0 if ok else 1
    TXT = "Ruled `inferred` on the binding row; the sibling claim is held."
    adj = {(V, "ZZZ-201"): {"basis": "inferred", "justification": TXT},
           (V, "ZZZ-202"): {"basis": "inferred", "justification": TXT},
           (V, "ZZZ-203"): {"basis": "inferred", "justification": TXT},
           (V, "ZZZ-204"): {"basis": "inferred", "justification": TXT},
           (V, "ZZZ-205"): {"basis": "inferred", "justification": TXT},
           (V, "ZZZ-206"): {"basis": "definition", "justification": TXT}}
    rows = [
        # agrees behind a [batch] prefix -> passes
        {"id": "ZZZ-201", "keyword": "MUST", "versions": [V], "normative_basis": "inferred",
         "normative_basis_justification": f"[batch-a] {TXT}"},
        # same length, one word reworded -> text-drift arm
        {"id": "ZZZ-202", "keyword": "MUST", "versions": [V], "normative_basis": "inferred",
         "normative_basis_justification": f"[batch-a] {TXT.replace('the sibling', 'its sibling')}"},
        # register carries an appended amendment the record never got -> text-drift arm
        {"id": "ZZZ-203", "keyword": "MUST", "versions": [V], "normative_basis": "inferred",
         "normative_basis_justification": f"[batch-a] {TXT} [2026-09-30] Anchor corrected."},
        # no [batch] prefix -> prefix arm
        {"id": "ZZZ-204", "keyword": "MUST", "versions": [V], "normative_basis": "inferred",
         "normative_basis_justification": TXT},
        # no justification at all -> absent arm
        {"id": "ZZZ-205", "keyword": "MUST", "versions": [V], "normative_basis": "inferred"},
        # register basis disagrees with the record -> basis-mismatch arm
        {"id": "ZZZ-206", "keyword": "MUST", "versions": [V], "normative_basis": "inferred",
         "normative_basis_justification": f"[batch-a] {TXT}"},
        # no adjudication rules it -> not this gate's business
        {"id": "ZZZ-207", "keyword": "MUST", "versions": [V], "normative_basis": "sentence"},
    ]
    try:
        errs = adjudication_drift_errors(rows, V, adj)
    except NameError as e:
        errs = f"NameError: {e}"
    fails = {i for i in (f"ZZZ-20{n}" for n in range(1, 8)) if isinstance(errs, list) and any(i in e for e in errs)}
    ok = fails == {"ZZZ-202", "ZZZ-203", "ZZZ-204", "ZZZ-205", "ZZZ-206"}
    bad += case("reword / register-only amendment / no prefix / absent / basis mismatch FAIL; "
                "agreeing row and unadjudicated row pass", ok, f"flagged {sorted(fails)} — {repr(errs)[:200]}")
    # the reword is same-length, so the char delta is +0 and the offset is what locates it
    reword = next((e for e in errs if "ZZZ-202" in e), "") if isinstance(errs, list) else ""
    bad += case("a same-length reword reports the first differing offset, not a bare +0",
                "first differ at offset" in reword and "+0" in reword, repr(reword)[:200])
    # and the record of this very repo must agree with its own register
    live = _adjudications()
    bad += case("the shipped adjudication record is non-empty and keyed (version, id)",
                bool(live) and all(isinstance(k, tuple) and len(k) == 2 for k in live), f"{len(live)} entries")
    return bad


def _selftest_normative_basis():
    """D2-11a (PLAN-v3 §2.4 / A6, decision 29) kill-tests, hermetic. Every mandatory row
    carries `normative_basis` in {sentence, table, bullet, pseudocode, schema, definition,
    inferred} OR sits in the version's normative_basis_review_queue (the nokw review set,
    D2-11b); `sentence` requires a MANDATORY keyword in the quote; `definition|inferred`
    require a review_signoffs batch naming the (version, id); the mechanical fill
    (requirements/tools/assign_normative_basis.py) classifies schema / sentence /
    pseudocode and queues the rest."""
    import importlib.util
    bad = 0
    V = "2026-08-25"
    def case(name, ok, detail=""):
        print(f"  {'✓' if ok else '✗'} basis: {name}" + ("" if ok else f"  <-- {detail}"))
        return 0 if ok else 1
    rows = [{"id": "ZZZ-101", "keyword": "MUST", "versions": [V], "quote": "The server MUST reply."},       # no basis, not queued
            {"id": "ZZZ-102", "keyword": "MUST", "versions": [V], "quote": "Return 200.",
             "normative_basis": "inferred"},                                                             # inferred, unsigned
            {"id": "ZZZ-103", "keyword": "MUST", "versions": [V], "quote": "| Create | POST /x |",
             "normative_basis": "sentence"},                                                             # sentence w/o keyword
            {"id": "ZZZ-104", "keyword": "MUST", "versions": [V], "quote": "The server MUST reply.",
             "normative_basis": "sentence"},                                                             # fine
            {"id": "ZZZ-105", "keyword": "MUST", "versions": [V], "quote": "Return 200."},                # no basis, queued -> ok
            {"id": "ZZZ-106", "keyword": "MUST", "versions": [V], "quote": "x", "normative_basis": "vibes"},  # bad enum
            {"id": "ZZZ-107", "keyword": "MUST", "versions": [V], "quote": "Return 200.",
             "normative_basis": "definition"},                                                           # definition, signed -> ok
            {"id": "ZZZ-108", "keyword": "SHOULD", "versions": [V], "quote": "x"}]                        # SHOULD: optional
    try:
        errs = basis_errors(rows, V, queued_ids={"ZZZ-105"}, signed_ids={"ZZZ-107"})
    except NameError as e:
        errs = f"NameError: {e}"
    ok = isinstance(errs, list) and all(any(i in e for e in errs) for i in ("ZZZ-101", "ZZZ-102", "ZZZ-103", "ZZZ-106")) \
        and not any(i in e for e in errs for i in ("ZZZ-104", "ZZZ-105", "ZZZ-107", "ZZZ-108"))
    bad += case("missing+unqueued / inferred-unsigned / sentence-without-keyword / bad enum FAIL; "
                "sentence-with-keyword, queued, signed definition, SHOULD pass", ok, repr(errs)[:220])
    tool = ROOT / "conformance" / "requirements" / "tools" / "assign_normative_basis.py"
    if not tool.exists():
        bad += case("assign_normative_basis fill fixture", False, f"{tool.relative_to(ROOT)} absent")
    else:
        spec = importlib.util.spec_from_file_location("assign_normative_basis", tool)
        nb = importlib.util.module_from_spec(spec); spec.loader.exec_module(nb)
        fx = [({"id": "F-1", "keyword": "MUST", "source": "ucp:source/schemas/x.json#L3", "quote": "\"required\": [\"id\"]"}, "schema"),
              ({"id": "F-2", "keyword": "MUST", "source": "ucp:docs/specification/x.md#L3", "quote": "The server **MUST** reply."}, "sentence"),
              ({"id": "F-3", "keyword": "MUST", "source": "ucp:docs/specification/x.md#L9", "quote": "if not key: return error()"}, "pseudocode"),
              ({"id": "F-4", "keyword": "MUST", "source": "ucp:docs/specification/x.md#L12", "quote": "| Create | POST /x |"}, None)]
        got = {r["id"]: nb.classify(r, fenced_lines={"docs/specification/x.md": {8, 9, 10}}) for r, _ in fx}
        ok = all(got[r["id"]] == want for r, want in fx)
        bad += case("fill fixture: schema / sentence / pseudocode (fenced line) / queue(None)", ok, repr(got)[:200])
    # B6 (W1 review V4): the queue is the ONLY thing making a null normative_basis acceptable,
    # so it is an exemption register and must carry the standard clock (decision 23 / D2-19:
    # its truth depends only on the spec pin -> the 90-day `pin-only` tier). An expired,
    # pin-drifted or unclocked queue confers nothing.
    import datetime as _dt
    today = _dt.date(2026, 9, 11)
    PIN = "cd78fb38"
    RR = {"date": "2026-09-11", "spec_pin": PIN, "rows_reread": 1, "findings": 0,
          "tool": "conformance/requirements/tools/reread_basis_queue.py"}
    live = {"version": V, "review_by": "2026-12-09", "spec_pin": PIN, "clock_tier": "pin-only",
            "converts_when": "D2-11b", "last_reread": RR, "queue": [{"id": "ZZZ-105"}]}
    try:
        clean = basis_queue_clock_errors(live, V, PIN, today, "normative_basis_review_queue.json")
        expired = basis_queue_clock_errors({**live, "review_by": "2026-09-10"}, V, PIN, today,
                                           "normative_basis_review_queue.json")
        drift = basis_queue_clock_errors({**live, "spec_pin": "deadbeef"}, V, PIN, today,
                                         "normative_basis_review_queue.json")
        unclocked = basis_queue_clock_errors({"version": V, "queue": [{"id": "ZZZ-105"}]}, V, PIN, today,
                                             "normative_basis_review_queue.json")
        badtier = basis_queue_clock_errors({**live, "clock_tier": "sideways"}, V, PIN, today,
                                           "normative_basis_review_queue.json")
    except NameError as e:
        clean = expired = drift = unclocked = badtier = f"NameError: {e}"
    ok = (clean == [] and
          isinstance(expired, list) and len(expired) == 1 and "2026-09-10" in expired[0]
          and "normative_basis_review_queue.json" in expired[0] and
          isinstance(drift, list) and any("deadbeef" in e for e in drift) and
          isinstance(unclocked, list) and len(unclocked) >= 1 and
          isinstance(badtier, list) and any("sideways" in e for e in badtier))
    bad += case("queue clock: live queue clean; expired review_by / spec_pin drift / no clock "
                "hands / bad clock_tier each FAIL naming the file",
                ok, repr((clean, expired, drift, unclocked, badtier))[:400])

    # decision 23's actual content: a clock is re-READ, never re-DATED. Nothing enforced
    # that — `review_by` was a free text date, so pushing the exemption out another 90 days
    # cost one edit and proved nothing, which is the whole failure mode the two-tier rule
    # was written against. The horizon is therefore measured FROM the recorded re-read:
    # to move `review_by` you must move `last_reread`, and that record names the pin it was
    # read at, the row count it covered and the tool that produced it. A record that does
    # not account for every row now queued is not a re-read of this queue.
    try:
        noread = basis_queue_clock_errors({k: v for k, v in live.items() if k != "last_reread"},
                                          V, PIN, today, "normative_basis_review_queue.json")
        stalepin = basis_queue_clock_errors({**live, "last_reread": {**RR, "spec_pin": "deadbeef"}},
                                            V, PIN, today, "normative_basis_review_queue.json")
        overrun = basis_queue_clock_errors({**live, "review_by": "2026-12-11"}, V, PIN, today,
                                           "normative_basis_review_queue.json")
        shortcount = basis_queue_clock_errors({**live, "queue": [{"id": "ZZZ-105"}, {"id": "ZZZ-109"}]},
                                              V, PIN, today, "normative_basis_review_queue.json")
    except NameError as e:
        noread = stalepin = overrun = shortcount = f"NameError: {e}"
    ok = (isinstance(noread, list) and any("last_reread" in e for e in noread) and
          isinstance(stalepin, list) and any("deadbeef" in e for e in stalepin) and
          isinstance(overrun, list) and any("2026-12-11" in e for e in overrun) and
          isinstance(shortcount, list) and any("rows_reread" in e for e in shortcount))
    bad += case("queue clock: a re-DATE without a recorded re-read FAILS — no `last_reread`, "
                "a re-read at a drifted pin, a `review_by` beyond 90 d from the re-read, or a "
                "record not covering every queued row each FAIL (decision 23: re-read, never re-date)",
                ok, repr((noread, stalepin, overrun, shortcount))[:460])
    # B6 follow-on: a REGENERATION must not drop the clock's own evidence. queue_doc()
    # rebuilds the queue file from a fixed key list, so any field added beside the clock
    # hands — notably the `last_reread` record a 90-day re-review writes, which is what
    # distinguishes a re-READ from a re-DATE (decision 23) — vanished on the next
    # `assign_normative_basis.py --apply`, silently, with the file still looking clocked.
    # The clock hands themselves must still be PRESERVED, not refreshed, and the queue
    # body must still be replaced by the freshly computed one.
    if "nb" in dir():
        import tempfile as _tf, os as _os
        with _tf.TemporaryDirectory() as _td:
            _qf = _os.path.join(_td, "normative_basis_review_queue.json")
            _old = {"_about": "A", "version": V, "spec_pin": PIN, "review_by": "2026-12-09",
                    "clock_tier": "pin-only", "converts_when": "D2-11b",
                    "queue": [{"id": "STALE-1"}],
                    "last_reread": {"date": "2026-11-28", "spec_pin": PIN, "rows_reread": 84}}
            json.dump(_old, open(_qf, "w"))
            _got = nb.queue_doc(_qf, V, [{"id": "FRESH-1"}])
        ok = (_got.get("last_reread") == _old["last_reread"] and
              _got.get("review_by") == "2026-12-09" and _got.get("spec_pin") == PIN and
              _got.get("_about") == "A" and _got.get("queue") == [{"id": "FRESH-1"}] and
              list(_got)[-1] == "queue")
        bad += case("queue regeneration carries forward the `last_reread` re-review record "
                    "(and every other unowned key), preserves the clock hands, replaces the "
                    "queue body, and still writes `queue` last so the file bytes do not move",
                    ok, f"lost {sorted(set(_old) - set(_got))}, keys {list(_got)}")
        # A brand-new queue must be born stamped. The derivation IS a read of every row at
        # the pin (that is what classify() just did to each one), so recording it is truthful,
        # and leaving it unrecorded would red the build the moment anyone regenerated a queue.
        with _tf.TemporaryDirectory() as _td:
            _fresh = nb.queue_doc(_os.path.join(_td, "absent.json"), V, [{"id": "A"}, {"id": "B"}])
        _rr = _fresh.get("last_reread") or {}
        ok = (_rr.get("rows_reread") == 2 and str(_rr.get("spec_pin"))[:8] == PIN and
              _rr.get("date") == date.today().isoformat() and
              basis_queue_clock_errors(_fresh, V, PIN, date.today(), "fresh") == [])
        bad += case("a brand-new queue is born with a `last_reread` record naming the derivation, "
                    "the pin and the row count, so it passes the clock gate without an edit",
                    ok, repr(_fresh)[:260])

        # A queue is REGENERATED in place, so the write must keep the file's own form. One of
        # the four carries its em dashes as real UTF-8 and three carry them escaped, so a
        # writer with a fixed ensure_ascii churns whichever three it disagrees with, over
        # punctuation, in a 500-line artifact that also has a bundle copy. dump_like already
        # solved this for the register files; the queue writer did not use it. A file that
        # does not exist yet has no form to keep, and must still be created.
        _wq = getattr(nb, "write_queue", None)
        with _tf.TemporaryDirectory() as _td:
            _u = _os.path.join(_td, "u.json")
            _d0 = {"_about": "dash \u2014 here", "queue": [{"id": "X"}]}
            open(_u, "w").write(json.dumps(_d0, indent=1, ensure_ascii=False) + "\n")
            _wq and _wq(_u, {**_d0, "queue": [{"id": "Y"}]})
            _rawu = open(_u, encoding="utf-8").read()
            _a = _os.path.join(_td, "a.json")
            open(_a, "w").write(json.dumps(_d0, indent=1) + "\n")
            _wq and _wq(_a, {**_d0, "queue": [{"id": "Y"}]})
            _rawa = open(_a, encoding="utf-8").read()
            _n = _os.path.join(_td, "new.json")
            _wq and _wq(_n, _d0)
            _rawn = open(_n, encoding="utf-8").read() if _os.path.exists(_n) else ""
        ok = bool(_wq) and ("\u2014" in _rawu and "\\u2014" not in _rawu and
              "\\u2014" in _rawa and "\u2014" not in _rawa and
              json.loads(_rawn) == _d0 and _rawn.endswith("\n"))
        bad += case("the queue writer keeps each file's own encoding (real dash stays real, "
                    "escaped stays escaped) and still creates a queue that does not exist yet",
                    ok, f"utf8={_rawu[:60]!r} ascii={_rawa[:60]!r} new={_rawn[:60]!r}")

    # and the real committed queues must carry a live clock (the gate's own data)
    try:
        real = []
        for _v in VERSIONS:
            _f = ROOT / "conformance" / "requirements" / _v / "normative_basis_review_queue.json"
            if _f.exists():
                _d = json.loads(_f.read_text())
                real += basis_queue_clock_errors(_d, _v, _pin_for(_v), date.today(),
                                                 f"requirements/{_v}/normative_basis_review_queue.json")
    except NameError as e:
        real = [f"NameError: {e}"]
    bad += case("the four committed normative_basis_review_queue.json files carry a live "
                "pin-only clock", real == [], repr(real)[:400])
    return bad



def _selftest_basis_signoff_declaration():
    """F5 G3 kill-tests, hermetic (synthetic sign-off documents, no file I/O).

    `normative_basis` in REVIEW_BASES (`definition`, `inferred`) is the one place where a
    HUMAN judgement, not a quoted keyword, is what makes a MUST a MUST (decision 29: an
    inferred MUST is kept only with a written, signed-off justification). The sign-off that
    licenses it must therefore be a sign-off ABOUT THE BASIS. Until this fix, any batch
    carrying a reviewer and a date that happened to name the id counted — so DSC-006 was
    treated as basis-signed by `coverage-check-0825-w1-2026-09-11`, a CHECK-conversion
    batch whose four re-derived properties are citation, kill, lane and strictness, and
    which never undertook to adjudicate a normative basis.

    The naming batch must now DECLARE that it covers normative_basis (`covers` contains
    "normative_basis"); a batch that does not declare it does not cover basis, whatever
    else it reviewed."""
    bad = 0
    V = "2026-08-25"

    def case(name, ok, detail=""):
        print(f"  {'✓' if ok else '✗'} basis-signoff: {name}" + ("" if ok else f"  <-- {detail}"))
        return 0 if ok else 1

    doc = {"signoffs": [
        # a batch that DECLARES basis coverage: its ids are basis sign-offs
        {"batch": "basis-adjudication", "reviewer": "r", "date": "2026-09-11",
         "covers": ["normative_basis"], "ids": {V: ["ZZZ-201"]}},
        # a coverage batch: reviewer + date + names the id, but declares nothing — the
        # exact shape that laundered DSC-006 and CHK-017 into "basis signed"
        {"batch": "coverage-check-w1", "reviewer": "r", "date": "2026-09-11",
         "ids": {V: ["ZZZ-202"]}},
        # a batch that declares a DIFFERENT coverage: still not a basis sign-off
        {"batch": "coverage-lock", "reviewer": "r", "date": "2026-09-11",
         "covers": ["coverage_lock"], "ids": {V: ["ZZZ-203"]}},
        # declares basis but carries no reviewer: not a valid sign-off at all
        {"batch": "unsigned-basis", "date": "2026-09-11",
         "covers": ["normative_basis"], "ids": {V: ["ZZZ-204"]}},
        # declares basis, names the id at ANOTHER version only
        {"batch": "basis-other-version", "reviewer": "r", "date": "2026-09-11",
         "covers": ["normative_basis"], "ids": {"2026-04-08": ["ZZZ-205"]}},
    ]}
    try:
        got = _signed_basis_ids(V, doc=doc)
    except TypeError as e:
        got = f"_signed_basis_ids has no `doc` parameter: {e}"
    ok = (isinstance(got, set) and "ZZZ-201" in got
          and not {"ZZZ-202", "ZZZ-203", "ZZZ-204", "ZZZ-205"} & got)
    bad += case("only a batch DECLARING `covers: normative_basis` (with reviewer + date, at "
                "this version) confers a basis sign-off; an undeclared coverage batch, a "
                "batch declaring other coverage, an unsigned batch and another version's "
                "batch each confer nothing", ok, repr(got)[:240])

    # end-to-end through basis_errors: an `inferred` row named ONLY by an undeclared
    # coverage batch must now FAIL, and the same row named by a declaring batch must pass
    rows = [{"id": "ZZZ-202", "keyword": "MUST", "versions": [V], "quote": "Return 200.",
             "normative_basis": "inferred"}]
    try:
        errs = basis_errors(rows, V, queued_ids=set(), signed_ids=_signed_basis_ids(V, doc=doc))
        rows2 = [{**rows[0], "id": "ZZZ-201"}]
        errs2 = basis_errors(rows2, V, queued_ids=set(), signed_ids=_signed_basis_ids(V, doc=doc))
    except TypeError as e:
        errs, errs2 = [f"TypeError: {e}"], ["TypeError"]
    ok = (isinstance(errs, list) and any("ZZZ-202" in e for e in errs) and errs2 == [])
    bad += case("an `inferred` row signed only by an undeclared batch FAILS the register "
                "gate; the same row signed by a declaring batch passes",
                ok, repr((errs, errs2))[:240])

    # and the REAL committed data: every REVIEW_BASES row at every version must be named
    # by a batch that DECLARES basis coverage (the gate's own data — this is the case that
    # caught DSC-006 leaning on coverage-check-0825-w1-2026-09-11)
    real = []
    for v in VERSIONS:
        vrows = load_version_rows(v)
        try:
            real += [e for e in basis_errors(vrows, v, queued_ids=_queued_basis_ids(v),
                                             signed_ids=_signed_basis_ids(v))
                     if "review_signoffs" in e]
        except TypeError as e:
            real.append(f"TypeError: {e}")
    bad += case("every committed definition|inferred row is named by a batch that declares "
                "it covers normative_basis", real == [], repr(real)[:400])
    return bad


def _selftest_review_basis_span():
    """F5 G4 kill-tests, hermetic (synthetic file lines, no vendored I/O).

    check_row's locality rule tolerated a quote sitting within +/-6 lines of ANY cited
    line. That window is wide enough to swallow a wrong anchor whole, and it did: TDS-001
    cited #L48 while its quoted clause sits at L49-L52, and SPL-004 cited #L95 for a quote
    that runs to L100. Both rows are exactly the ones where a human sign-off, not a quoted
    RFC-2119 keyword, is what makes the MUST a MUST (normative_basis in REVIEW_BASES), so
    the citation a reviewer re-reads has to be the citation the quote is actually at.

    For a REVIEW_BASES row the cited span must now equal the span the quote OCCUPIES,
    exactly, and the mismatch is a hard failure (SPAN_OFF), not the ungated WARN that
    LINE_OFF has always been. Every other row keeps the +/-6 tolerance: the strictness goes
    exactly where the load-bearing human judgement is."""
    bad = 0

    def case(name, ok, detail=""):
        print(f"  {'✓' if ok else '✗'} basis-span: {name}" + ("" if ok else f"  <-- {detail}"))
        return 0 if ok else 1

    # a synthetic file; the quoted sentence wraps L4-L6, and L1 is a decoy
    flines = [
        "# Three-D Secure Challenge",                                  # 1
        "",                                                             # 2
        "Platforms SHOULD surface the challenge inline.",                # 3
        "The business **MUST** return a `challenge_url` whose origin",   # 4
        "matches the issuer's registered origin, and **MUST NOT**",      # 5
        "forward the shopper to any other host.",                        # 6
        "",                                                             # 7
        "See the error table below.",                                    # 8
    ]
    quote = ("The business **MUST** return a `challenge_url` whose origin\n"
             "matches the issuer's registered origin, and **MUST NOT**\n"
             "forward the shopper to any other host.")
    try:
        span = quote_line_span(flines, quote)
    except NameError as e:
        span = f"NameError: {e}"
    bad += case("quote_line_span finds the span the quote actually occupies",
                span == (4, 6), repr(span))

    # the planted defect: the TDS-001 shape — an `inferred` row citing ONE line that sits
    # just before the quote's real span, inside the old +/-6 window
    wrong = {"id": "ZZZ-301", "keyword": "MUST", "normative_basis": "inferred",
             "source": "ucp:docs/specification/x.md#L3", "quote": quote}
    right = {**wrong, "id": "ZZZ-302", "source": "ucp:docs/specification/x.md#L4-L6"}
    # the SPL-004 shape: the cite is the FIRST line of a multi-line quote, so it is inside
    # the quote but does not name the span a reviewer must re-read
    short = {**wrong, "id": "ZZZ-303", "source": "ucp:docs/specification/x.md#L4"}
    # a row with a non-REVIEW_BASES basis keeps the tolerance: same 1-line-off cite passes
    tolerated = {**wrong, "id": "ZZZ-304", "normative_basis": "sentence"}
    try:
        got = {r["id"]: check_row(r, flines=flines)[0]
               for r in (wrong, right, short, tolerated)}
    except TypeError as e:
        got = f"check_row has no `flines` parameter: {e}"
    ok = (isinstance(got, dict)
          and got["ZZZ-301"] == "SPAN_OFF" and got["ZZZ-303"] == "SPAN_OFF"
          and got["ZZZ-302"] == "OK" and got["ZZZ-304"] == "OK")
    bad += case("REVIEW_BASES row whose cite is 1 line off, or names only the first line of "
                "a multi-line quote, is SPAN_OFF; the exact span is OK; a `sentence` row "
                "with the same off-by-one cite keeps the +/-6 tolerance", ok, repr(got)[:240])

    # SPAN_OFF must GATE. LINE_OFF has always been an ungated WARN — a warning is how both
    # wrong anchors survived — so prove the status is in the gate's failure set.
    try:
        gates = "SPAN_OFF" in GATING_ROW_STATUSES
    except NameError as e:
        gates = f"NameError: {e}"
    bad += case("SPAN_OFF is a GATING status (not an ungated WARN like LINE_OFF)",
                gates is True, repr(gates))

    # and the REAL committed data: every REVIEW_BASES row's cite is exact
    real = []
    for v in VERSIONS:
        ucp_dir = VERSION_TREE.get(v, "ucp")
        for r in load_version_rows(v):
            if r.get("normative_basis") not in REVIEW_BASES:
                continue
            if v not in (r.get("versions") or [v]):
                continue
            try:
                st, detail = check_row(r, ucp_dir)
            except TypeError as e:
                st, detail = "TypeError", str(e)
            if st != "OK":
                real.append(f"{v} {r['id']}: {st}: {detail}")
    bad += case("every committed definition|inferred row cites the exact span its quote "
                "occupies", real == [], repr(real)[:400])
    return bad

def _selftest_roles():
    """D2-08 (PLAN-v3 §2.5 / A4) kill-tests, hermetic (synthetic rows, no vendored I/O).

    role fixture: every mandatory row carries `role` (enum) + `role_provenance`
    (enum or review:<batch>); the agent-denominator lock and the roles agree BOTH
    ways (a locked id is platform|both|host; a platform|both|host row is locked);
    the review queue is empty; an agent CHECK grades only an agent-lane row (one-lane
    rule); every register area is listed in _area_capabilities.json and every
    capability it names exists in the vendored spec (RV1 #15); assign_roles' 7-row
    fixture reproduces the expected roles and queues the 7th."""
    import importlib.util
    bad = 0
    V = "2026-08-25"
    def case(name, ok, detail=""):
        print(f"  {'✓' if ok else '✗'} roles: {name}" + ("" if ok else f"  <-- {detail}"))
        return 0 if ok else 1
    rows = [{"id": "ZZZ-001", "keyword": "MUST", "versions": [V]},                       # no role
            {"id": "ZZZ-002", "keyword": "MUST", "versions": [V], "role": "business",
             "role_provenance": "subject"},                                             # business but locked
            {"id": "ZZZ-003", "keyword": "MUST", "versions": [V], "role": "platform",
             "role_provenance": "agent-lock"},                                          # platform, unlocked
            {"id": "ZZZ-004", "keyword": "MUST", "versions": [V], "role": "wizard",
             "role_provenance": "subject"},                                             # bad enum
            {"id": "ZZZ-005", "keyword": "MUST", "versions": [V], "role": "both",
             "role_provenance": "review:roles-2026-09"},                                # fine
            {"id": "ZZZ-006", "keyword": "SHOULD", "versions": [V]}]                    # SHOULD: role optional
    try:
        errs = role_errors(rows, V, lock_ids={"ZZZ-002", "ZZZ-005"})
    except NameError as e:
        errs = f"NameError: {e}"
    ok = isinstance(errs, list) and \
        any("ZZZ-001" in e for e in errs) and any("ZZZ-002" in e for e in errs) and \
        any("ZZZ-003" in e for e in errs) and any("ZZZ-004" in e for e in errs) and \
        not any("ZZZ-005" in e or "ZZZ-006" in e for e in errs)
    bad += case("row without role / business-but-locked / platform-but-unlocked / bad enum "
                "each FAIL; a review:* both row and a SHOULD row pass", ok, repr(errs)[:200])
    try:
        q = queue_errors([{"id": "ZZZ-009", "heuristic": None}], V)
        q0 = queue_errors([], V)
    except NameError as e:
        q, q0 = f"NameError: {e}", None
    bad += case("non-empty role_review_queue -> FAIL; empty -> ok",
                isinstance(q, list) and len(q) == 1 and q0 == [], repr(q)[:200])
    try:
        le = lane_errors([{"id": "ZZZ-010", "keyword": "MUST", "versions": [V], "role": "business"},
                          {"id": "ZZZ-011", "keyword": "MUST", "versions": [V], "role": "platform"},
                          {"id": "ZZZ-012", "keyword": "MUST", "versions": [V], "role": "both"}],
                         V, agent_check_ids={"ZZZ-010", "ZZZ-011", "ZZZ-012"})
    except NameError as e:
        le = f"NameError: {e}"
    bad += case("agent CHECK on a business-only row -> FAIL (one-lane rule); platform/both ok",
                isinstance(le, list) and [e for e in le if "ZZZ-010" in e] and
                not [e for e in le if "ZZZ-011" in e or "ZZZ-012" in e], repr(le)[:200])
    try:
        ae = area_map_errors({"cart": "dev.ucp.shopping.cart", "overview": None,
                              "orphan": "dev.ucp.shopping.nope"},
                             register_areas={"cart", "overview", "loyalty"},
                             spec_capabilities={"dev.ucp.shopping.cart"})
    except NameError as e:
        ae = f"NameError: {e}"
    bad += case("area map: unlisted register area FAILS; capability absent from the vendored "
                "spec FAILS; null (core) and a known capability pass",
                isinstance(ae, list) and any("loyalty" in e for e in ae) and
                any("dev.ucp.shopping.nope" in e for e in ae) and len(ae) == 2, repr(ae)[:200])
    # assign_roles.py 7-row fixture (heuristic §A4: lock / NAB / client-bound / subject /
    # direction / conflict-queue), imported from requirements/tools.
    tool = ROOT / "conformance" / "requirements" / "tools" / "assign_roles.py"
    if not tool.exists():
        bad += case("assign_roles.py 7-row fixture", False, f"{tool.relative_to(ROOT)} absent")
    else:
        spec = importlib.util.spec_from_file_location("assign_roles", tool)
        ar = importlib.util.module_from_spec(spec); spec.loader.exec_module(ar)
        fx = [
            {"id": "F-001", "keyword": "MUST", "quote": "Businesses MUST return the full resource."},
            {"id": "F-002", "keyword": "MUST", "quote": "The Platform MUST send the entire object."},
            {"id": "F-003", "keyword": "MUST", "quote": "Both the Platform and the Business MUST use HTTPS."},
            {"id": "F-004", "keyword": "MUST", "quote": "Requests MUST carry an Idempotency-Key header."},
            {"id": "F-005", "keyword": "MUST", "quote": "The response MUST include a `status` field."},
            {"id": "F-006", "keyword": "MUST", "quote": "The payment handler MUST tokenize the credential."},
            {"id": "F-007", "keyword": "MUST", "quote": "Platforms MUST cache the profile."},   # conflict: subject platform, not locked
        ]
        got = {r["id"]: ar.assign(r, lock_ids={"F-002"}, agent_extra=set(), nab=set(), cb=set())
               for r in fx}
        want = {"F-001": ("business", "subject", None), "F-002": ("platform", "agent-lock", None),
                "F-003": ("both", "subject", None), "F-004": ("platform", "direction", None),
                "F-005": ("business", "direction", None)}
        ok = all(got[k][:2] == want[k][:2] and got[k][2] is None for k in want) \
            and got["F-006"][0] == "handler" and got["F-006"][2] is not None \
            and got["F-007"][2] is not None
        bad += case("assign_roles 7-row fixture: 5 resolved as expected, handler + platform-"
                    "unlocked conflict queued", ok, repr(got)[:300])
    return bad


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
