#!/usr/bin/env python3
"""
sources_age.py — the drift tripwire for SOURCES.lock.json.

Our verdicts are only as trustworthy as our pinned sources. Pins are deliberate
(never track moving branches for a graded run), but a pin that silently ages for a
month means we validate against a stale reference/oracle and never notice — exactly
what happened to the ucp-schema oracle (pinned 2026-06-30, two engine changes landed
before we re-pinned 2026-07-29).

This tool WARNS (never fails) when a source pinned to a moving ref (`main`) has fallen
more than `threshold_days` behind its upstream branch HEAD. It is informational by
design: updates stay deliberate, but "silently stale" becomes visible.

Two modes:
  --check     live network check via `gh api` and `curl` (used by preflight). Exit codes
              (D2-03, PLAN-v3 §2.8 — FAIL-not-SKIP):
                0  every pinned tag still has its locked identity (or its move is
                   acknowledged, unexpired, in known_tag_moves.json — D2-17), AND every
                   recorded published package cut still matches its registry;
                1  a spec tag MOVED (dereferenced commit or tag object differs from the
                   lock) and is not acknowledged, OR a package registry is AHEAD of the
                   cut we recorded against it;
                2  the check could not run: `gh` not found (GH_BIN -> which gh -> known
                   paths), a tag identity could not be fetched (offline), or a recorded
                   registry could not be read.

              PACKAGE REGISTRY DRIFT is the second fatal class, added 2026-12-08. A pinned
              source is a git sha and a moved tag is caught above, but a PUBLISHED package
              is neither: `npm latest is 0.5.1` can go false with no pin changing. On
              2026-12-04 PyPI, npm and crates.io all published new cuts and three
              known-issues rows stated the old ones for four days with 153 gates green.
              The records live in known_registry_cuts.json (npm, crates) and in
              known_sdk_drops.json `sdk.pypi_latest_observed` (pypi, which also drives
              `expires_on.pypi_ucp_sdk_gt`), and a registry ahead of its record FAILS,
              because an acknowledgement judged against a stale record is one nobody
              verified. A record AHEAD of the registry is not a finding.
              Branch-staleness and release-branch drift stay INFORMATIONAL (printed,
              never change the exit code): re-pins are deliberate.
  --selftest  run the embedded deterministic unit tests on the pure logic (used as a
              run_suite gate). Exit 0 on pass, 1 on failure. Network only for case L's
              own subprocess (which is told gh is absent).

TAG IDENTITY (D2-03): a spec version is pinned to a release tag whose identity is the
pair (tag object sha, dereferenced commit). Upstream can re-point a tag (v2026-04-08
was re-pointed 2026-09-09 to a25a4a24, ucp#813 — the pinned artifact a2d8bf0b is no
longer what the published tag names) or re-tag the same commit. `--check` fetches
both live and compares them with the lock's `commit` / `tag_object_sha` — never
dates, which a re-tag can carry unchanged. Findings print as
  TAG MOVED v2026-04-08: locked a2d8bf0b -> a25a4a24 (tag object ebac9d15, tagger 2026-04-13)

Sources pinned to a RELEASE TAG (the spec versions, v2026-04-08 etc.) are reported
separately as an informational "newer release available" note when a newer version
tag exists — that is a version-bump DECISION, not staleness, so it never warns.

Two blind spots this tool ALSO closes (P1-12):

  1. The AP2 reference pin. The AP2 mandate testbed pins a reference implementation
     (google-agentic-commerce/AP2) that used to live ONLY as prose in
     testbed/provenance.py, so an AP2 upstream release was watched by nobody. It is
     now a real locked source (`ap2_reference`, ref `main`) and rides the same
     branch-drift path as every other moving pin — which is the concrete re-pin
     trigger the P1-9 self-expiring AP2-defect guard needs to become real.

  2. Release-branch-past-tag drift. A spec version is pinned to a release TAG (the
     normative artifact), but the release BRANCH it was cut from is live and can
     receive post-tag cherry-picks. A tag pin never "ages" against a branch HEAD, so
     that advance was invisible. For any tag pin carrying a `release_branch`, we now
     also compare the pinned tag commit against that branch HEAD and WARN when the
     branch has advanced ("tag is the release artifact; branch advanced N commits —
     review whether normative"). This never forces a re-pin; it only makes the drift
     visible (consistent with the SOURCES.lock spec-version notes).
"""
import json, re
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOCK = ROOT / "conformance" / "SOURCES.lock.json"
KNOWN_TAG_MOVES = ROOT / "conformance" / "ci" / "known_tag_moves.json"
THRESHOLD_DAYS = 21
GH_KNOWN_PATHS = (pathlib.Path.home() / "shn" / "tools" / "bin" / "gh",
                  pathlib.Path("/opt/homebrew/bin/gh"), pathlib.Path("/usr/local/bin/gh"),
                  pathlib.Path("/usr/bin/gh"))


def _resolve_gh():
    """The gh binary: $GH_BIN (must exist) -> `which gh` -> known install paths -> None.
    An explicit GH_BIN that does not exist is NOT silently replaced by another gh —
    the caller asked for that one."""
    import shutil
    env = os.environ.get("GH_BIN")
    if env:
        return env if os.path.isfile(env) and os.access(env, os.X_OK) else None
    found = shutil.which("gh")
    if found:
        return found
    for p in GH_KNOWN_PATHS:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


GH = _resolve_gh() or ""


# ----------------------------------------------------------------------------- pure logic
def _parse_iso(s):
    """Parse an ISO-8601 UTC timestamp (with or without trailing Z) to aware datetime."""
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def branch_entries(lock):
    """Extract the sources pinned to a MOVING ref (a branch, not a version tag) —
    these are the ones that silently drift. Returns a list of dicts:
    {key, repo, ref, pinned_sha, pinned_date}."""
    s = lock.get("sources", lock)
    out = []
    # the named single-repo sources. ap2_reference is the AP2 interop-oracle pin
    # (testbed/provenance.py REFERENCE_SHA) — pinned to `main`, so it drifts silently
    # unless watched here; watching it is what makes the P1-9 re-pin trigger real.
    for key in ("reference_sample_server", "reference_sdk", "schema_validator",
                "official_conformance_suite", "ap2_reference"):
        e = s.get(key)
        if not isinstance(e, dict):
            continue
        ref = e.get("ref", "")
        # a branch ref is a moving target; a tag/explicit-version pin is deliberate.
        if _is_branch_ref(ref):
            out.append({"key": key, "repo": e.get("repo", ""), "ref": ref,
                        "pinned_sha": e.get("commit", ""),
                        "pinned_date": e.get("commit_date", "")})
    return out


def _is_branch_ref(ref):
    """True for a moving branch ref (main/master/develop). A version tag (v2026-...),
    a bare SHA, or an empty ref is treated as a deliberate, non-drifting pin."""
    return ref in ("main", "master", "develop", "HEAD")


def evaluate(entries, upstream, now_iso, threshold_days=THRESHOLD_DAYS):
    """PURE staleness logic. Given branch-pinned `entries` and an `upstream` map
    {key: {"sha", "date"}} (the current upstream branch HEAD), return the list of
    findings for pins that are BOTH (a) not at the upstream HEAD and (b) whose upstream
    HEAD is >= threshold_days newer than the pinned commit.

    A finding: {key, repo, days_behind, pinned_sha, head_sha, threshold_days}.
    Entries with no upstream data (offline / lookup failed) are skipped, not flagged."""
    now = _parse_iso(now_iso)
    findings = []
    for e in entries:
        up = upstream.get(e["key"])
        if not up or not up.get("sha") or not up.get("date"):
            continue                                   # no data -> cannot judge; skip
        if up["sha"] == e["pinned_sha"]:
            continue                                   # at HEAD -> fresh
        try:
            pinned_dt = _parse_iso(e["pinned_date"]) if e.get("pinned_date") else None
            head_dt = _parse_iso(up["date"])
        except (ValueError, AttributeError):
            continue
        # age = how far the upstream HEAD has moved past our pinned commit, in days.
        # Use the pinned commit date when present, else fall back to now-vs-head.
        anchor = pinned_dt or now
        days_behind = (head_dt - anchor).days
        if days_behind >= threshold_days:
            findings.append({
                "key": e["key"], "repo": e.get("repo", ""),
                "days_behind": days_behind,
                "pinned_sha": e["pinned_sha"][:12], "head_sha": up["sha"][:12],
                "threshold_days": threshold_days,
            })
    return findings


def tag_release_entries(lock):
    """Extract spec version entries that are pinned to a TAG (the normative release
    artifact) but also declare a live `release_branch`. A tag pin never ages against a
    branch HEAD, so a release branch advancing past its tag is invisible to the
    staleness path above. Returns a list of dicts:
    {key, repo, tag, release_branch, pinned_sha}."""
    s = lock.get("sources", lock)
    spec = s.get("spec", {})
    repo = spec.get("repo", "")
    out = []
    for ver, e in spec.get("versions", {}).items():
        if not isinstance(e, dict):
            continue
        rb = e.get("release_branch")
        pinned = e.get("commit", "")
        if rb and pinned:
            out.append({"key": f"spec/{ver}", "repo": repo,
                        "tag": e.get("tag", ""), "release_branch": rb,
                        "pinned_sha": pinned})
    return out


def evaluate_release_drift(entries, release_heads):
    """PURE release-branch-past-tag logic. For each tag-pinned `entry` tracking a live
    release branch, compare the pinned tag commit against the release-branch HEAD
    (`release_heads` = {key: {"sha", "ahead"}}). A finding when the branch HEAD DIFFERS
    from the pinned tag commit — i.e. the branch has advanced past the release artifact.

    This is NOT staleness and NEVER forces a re-pin: the tag stays the pinned artifact.
    It only makes 'branch moved past the tag' visible for a normative review.
    A finding: {key, repo, tag, release_branch, pinned_sha, head_sha, ahead}.
    Entries with no upstream data (offline / lookup failed) are skipped, not flagged."""
    findings = []
    for e in entries:
        rh = release_heads.get(e["key"])
        if not rh or not rh.get("sha"):
            continue                                   # no data -> cannot judge; skip
        if rh["sha"] == e["pinned_sha"]:
            continue                                   # branch still at the tag -> no drift
        findings.append({
            "key": e["key"], "repo": e.get("repo", ""),
            "tag": e.get("tag", ""), "release_branch": e["release_branch"],
            "pinned_sha": e["pinned_sha"][:12], "head_sha": rh["sha"][:12],
            "ahead": rh.get("ahead"),
        })
    return findings


def tag_entries(lock):
    """Every spec version pinned to a tag: {key, repo, tag, commit, tag_object_sha}
    (the lock's locked identity; `tag_object_sha` absent in a lock that predates
    D2-03 — then only the commit is compared)."""
    s = lock.get("sources", lock)
    spec = s.get("spec", {})
    repo = spec.get("repo", "")
    out = []
    for ver, e in spec.get("versions", {}).items():
        if isinstance(e, dict) and e.get("tag") and e.get("commit"):
            out.append({"key": f"spec/{ver}", "version": ver, "repo": repo, "tag": e["tag"],
                        "commit": e["commit"], "tag_object_sha": e.get("tag_object_sha")})
    return out


def _same_sha(a, b):
    """Prefix-tolerant sha equality (locks may carry 8-hex, the API 40-hex)."""
    a, b = (a or "").lower(), (b or "").lower()
    n = min(len(a), len(b))
    return n >= 7 and a[:n] == b[:n]


def evaluate_tag_identity(entries, identities):
    """PURE tag-identity logic. `identities` = {key: {tag_object_sha, tag_object_type,
    commit, tagger_date}} as fetched live. A finding when the dereferenced COMMIT
    differs from the lock's `commit`, OR the TAG OBJECT sha differs from the lock's
    `tag_object_sha` (when the lock carries one) — a re-tag of the same commit is an
    identity change too. Dates are never compared (a re-tag can copy the date).
    Entries with no live identity are skipped (the caller decides whether that is
    fatal). A finding: {key, version, tag, from, to, tag_object, tag_object_from,
    tagger_date}."""
    findings = []
    for e in entries:
        live = identities.get(e["key"])
        if not live or not live.get("commit"):
            continue
        commit_moved = not _same_sha(live["commit"], e["commit"])
        object_moved = bool(e.get("tag_object_sha")) and \
            not _same_sha(live.get("tag_object_sha"), e["tag_object_sha"])
        if commit_moved or object_moved:
            findings.append({
                "key": e["key"], "version": e.get("version"), "tag": e["tag"],
                "from": e["commit"][:8], "to": live["commit"][:8],
                "tag_object": (live.get("tag_object_sha") or "")[:8],
                "tag_object_from": (e.get("tag_object_sha") or "")[:8] or None,
                "tagger_date": live.get("tagger_date"),
            })
    return findings


# ------------------------------------------------------------------------- live network
def fetch_tag_identity(repo, tag):
    """{tag_object_sha, tag_object_type, commit, tagger_date} for repo's `tag` via
    gh api (refs/tags -> object; an annotated tag is dereferenced through
    git/tags/<sha>; a lightweight tag IS its commit). None on any failure."""
    try:
        p = subprocess.run([GH, "api", f"repos/{repo}/git/ref/tags/{tag}",
                            "--jq", "{sha: .object.sha, type: .object.type}"],
                           capture_output=True, text=True, timeout=20)
        if p.returncode != 0:
            return None
        ref = json.loads(p.stdout)
        obj_sha, obj_type = ref.get("sha", ""), ref.get("type", "")
        if obj_type == "commit":
            return {"tag_object_sha": obj_sha, "tag_object_type": "commit",
                    "commit": obj_sha, "tagger_date": None}
        q = subprocess.run([GH, "api", f"repos/{repo}/git/tags/{obj_sha}",
                            "--jq", "{commit: .object.sha, date: .tagger.date}"],
                           capture_output=True, text=True, timeout=20)
        if q.returncode != 0:
            return None
        t = json.loads(q.stdout)
        return {"tag_object_sha": obj_sha, "tag_object_type": "tag",
                "commit": t.get("commit", ""), "tagger_date": t.get("date")}
    except Exception:
        return None


def fetch_tag_identities(entries):
    """{key: identity} for every tag entry whose identity could be fetched."""
    out = {}
    for e in entries:
        ident = fetch_tag_identity(e["repo"], e["tag"]) if e.get("repo") else None
        if ident:
            out[e["key"]] = ident
    return out


def _gh_head(repo, ref):
    """Return {"sha","date"} for repo@ref via gh api, or None on any failure."""
    try:
        p = subprocess.run(
            [GH, "api", f"repos/{repo}/commits/{ref}",
             "--jq", "{sha: .sha, date: .commit.committer.date}"],
            capture_output=True, text=True, timeout=20)
        if p.returncode != 0:
            return None
        d = json.loads(p.stdout)
        return {"sha": d.get("sha", ""), "date": d.get("date", "")}
    except Exception:
        return None


def fetch_upstream(entries):
    """Look up the upstream branch HEAD for each branch-pinned entry. Returns a
    {key: {"sha","date"}} map (missing keys where the lookup failed)."""
    upstream = {}
    for e in entries:
        if not e.get("repo") or not e.get("ref"):
            continue
        head = _gh_head(e["repo"], e["ref"])
        if head:
            upstream[e["key"]] = head
    return upstream


def _gh_ahead(repo, base, head):
    """Commits `head` is ahead of `base` via the compare API, or None on any failure."""
    try:
        p = subprocess.run(
            [GH, "api", f"repos/{repo}/compare/{base}...{head}", "--jq", ".ahead_by"],
            capture_output=True, text=True, timeout=20)
        if p.returncode != 0:
            return None
        return int(p.stdout.strip())
    except Exception:
        return None


def fetch_release_heads(entries):
    """Look up the release-branch HEAD (and commits-ahead-of-tag) for each tag-pinned
    entry that tracks a live release branch. Returns {key: {"sha","ahead"}} (missing
    keys where the lookup failed)."""
    heads = {}
    for e in entries:
        repo = e.get("repo")
        rb = e.get("release_branch")
        if not repo or not rb:
            continue
        head = _gh_head(repo, rb)
        if not head or not head.get("sha"):
            continue
        heads[e["key"]] = {"sha": head["sha"],
                           "ahead": _gh_ahead(repo, e.get("pinned_sha", ""), rb)}
    return heads


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- package registry drift
# A pinned SOURCE is a git sha and a tag move is caught above. A PUBLISHED PACKAGE is
# different: `known_sdk_drops.json` records the latest published cut it was derived against
# (`sdk.pypi_latest_observed`) and validate_dual_oracle expires its acknowledgements once the
# registry passes it. That record is written by hand, so it can silently fall behind, and on
# 2026-12-04 it did: PyPI published ucp-sdk 20260825.0.0 while the record still read 0.5.0,
# and nothing in 153 gates noticed for four days. This check keeps the record honest.
KNOWN_SDK_DROPS = ROOT / "conformance" / "ci" / "known_sdk_drops.json"


def _pkg_key(v):
    """Sortable key for a package version. Numeric segments compare numerically so
    20260825.0.0 > 0.5.0; a non-numeric segment never raises, it sorts below any number.
    Deliberately NOT full PEP 440: it does not treat `1.0.0.dev0` as a pre-release of
    `1.0.0`, which is fine here because the only question asked is whether the registry has
    moved PAST what we recorded."""
    out = []
    for seg in str(v).split("."):
        m = re.match(r"(\d+)(.*)", seg)
        out.append((int(m.group(1)), m.group(2)) if m else (-1, seg))
    return out


KNOWN_REGISTRY_CUTS = ROOT / "conformance" / "ci" / "known_registry_cuts.json"


def recorded_registry_versions(drops_path=None, cuts_path=None):
    """{registry_key: recorded latest-published version}, merged from the two homes.

    known_sdk_drops.json owns `pypi:ucp-sdk`, because there the value also drives
    `expires_on.pypi_ucp_sdk_gt`; known_registry_cuts.json owns every other registry we
    make a published-cut claim about. The drops file wins on any key it supplies, so one
    value never has two homes that can disagree."""
    out = {}
    c = pathlib.Path(cuts_path) if cuts_path else KNOWN_REGISTRY_CUTS
    if c.exists():
        for key, e in json.loads(c.read_text()).items():
            if key.startswith("_") or not isinstance(e, dict):
                continue
            if e.get("observed"):
                out[key] = e["observed"]
    p = pathlib.Path(drops_path) if drops_path else KNOWN_SDK_DROPS
    if p.exists():
        obs = (json.loads(p.read_text()).get("sdk") or {}).get("pypi_latest_observed")
        if obs:
            out["pypi:ucp-sdk"] = obs
    return out


def evaluate_registry_drift(recorded, live):
    """[findings] where our recorded observation is BEHIND the registry, or where the
    registry could not be read. A record that is AHEAD (a yank, or a pre-release we noted)
    is NOT a finding: the rule is only that our record must not lag."""
    out = []
    for key in sorted(recorded):
        rec = recorded[key]
        got = live.get(key)
        if got is None:
            out.append({"key": key, "recorded": rec, "live": None, "unreachable": True})
            continue
        if _pkg_key(got) > _pkg_key(rec):
            out.append({"key": key, "recorded": rec, "live": got, "unreachable": False})
    return out


def fetch_pypi_latest(package, timeout=10):
    """The dist-tag latest on PyPI, or None when it cannot be read (never raises).

    Shells out to curl rather than using urllib, for the same reason this module shells out
    to gh: urllib validates against Python's own CA bundle, which a framework install may
    not have (measured here: CERTIFICATE_VERIFY_FAILED, unable to get local issuer
    certificate, while curl on the system trust store answers 200). A gate that reports
    `offline` because of a missing CA file would be worse than no gate, so the transport is
    the one the machine actually trusts. No request carries anything but a generic agent."""
    try:
        out = subprocess.run(
            ["curl", "-sSf", "--max-time", str(timeout),
             "-H", "User-Agent: spck-conformance-sources-age",
             f"https://pypi.org/pypi/{package}/json"],
            capture_output=True, text=True, timeout=timeout + 5)
        if out.returncode != 0 or not out.stdout:
            return None
        return (json.loads(out.stdout).get("info") or {}).get("version")
    except Exception:
        return None


def _curl_json(url, timeout=10):
    """GET json via curl (see fetch_pypi_latest for why not urllib). None on any failure."""
    try:
        out = subprocess.run(
            ["curl", "-sSf", "--max-time", str(timeout),
             "-H", "User-Agent: spck-conformance-sources-age", url],
            capture_output=True, text=True, timeout=timeout + 5)
        if out.returncode != 0 or not out.stdout:
            return None
        return json.loads(out.stdout)
    except Exception:
        return None


def fetch_npm_latest(package, timeout=10):
    """npm dist-tags.latest, or None. The package name is URL-escaped so a scoped name
    like @ucp-js/sdk resolves (the registry wants @ucp-js%2Fsdk)."""
    import urllib.parse
    d = _curl_json(f"https://registry.npmjs.org/{urllib.parse.quote(package, safe='@')}", timeout)
    return ((d or {}).get("dist-tags") or {}).get("latest")


def fetch_crates_latest(crate, timeout=10):
    """crates.io newest_version, or None."""
    d = _curl_json(f"https://crates.io/api/v1/crates/{crate}", timeout)
    return ((d or {}).get("crate") or {}).get("newest_version")


REGISTRY_FETCHERS = {"pypi": fetch_pypi_latest, "npm": fetch_npm_latest,
                     "crates": fetch_crates_latest}


def fetch_registry_versions(recorded):
    """{registry_key: live version} for every key we hold a record for. A key whose scheme
    has no fetcher is left OUT, which surfaces as `unreachable` rather than as a silent
    pass: an unknown scheme must not read as agreement."""
    live = {}
    for key in recorded:
        scheme, _, name = key.partition(":")
        fn = REGISTRY_FETCHERS.get(scheme)
        if fn is None:
            continue
        v = fn(name)
        if v is not None:
            live[key] = v
    return live


def load_known_tag_moves(path=KNOWN_TAG_MOVES):
    """Acknowledged tag moves (D2-17): [{tag, repo, from, to, tag_object, decision,
    reason, review_by, spec_pin, ...}]. Missing file -> []."""
    try:
        return json.load(open(path)).get("moves", [])
    except Exception:
        return []


def acknowledged_move(finding, moves, today):
    """The unexpired acknowledgement entry matching this TAG MOVED finding on
    (tag, from, to, tag_object) — or None. An entry whose review_by is past is as
    good as absent (fail-noisy self-expiry); a different `to` is a NEW move."""
    for m in moves:
        if m.get("tag") != finding["tag"]:
            continue
        if not (_same_sha(m.get("from"), finding["from"]) and _same_sha(m.get("to"), finding["to"])
                and _same_sha(m.get("tag_object"), finding["tag_object"])):
            continue
        try:
            expired = datetime.fromisoformat(m.get("review_by", "")).date() < today
        except Exception:
            expired = True
        if expired:
            continue
        return m
    return None


def stale_acknowledgements(moves, lock):
    """D2-15: entries of known_tag_moves.json whose `to` is ALREADY the lock's pinned
    commit for their tag — the move has been resolved by a re-pin, so the entry is stale
    and must be deleted (left behind it would pre-acknowledge the next move to that sha
    and keep an expiry clock on a resolved fact)."""
    s = lock.get("sources", lock)
    by_tag = {e.get("tag"): e.get("commit") for e in s.get("spec", {}).get("versions", {}).values()
              if isinstance(e, dict)}
    return [m for m in moves if _same_sha(m.get("to"), by_tag.get(m.get("tag")))]


def run_check(today=None):
    """Live drift check for preflight. Exit 0 / 1 / 2 (see the module docstring).

      FATAL   (rc 1): a pinned spec TAG MOVED — dereferenced commit or tag object differs
              from the lock — and no unexpired acknowledgement in known_tag_moves.json.
      FATAL   (rc 2): gh not found, or a tag identity could not be fetched (offline).
      INFORMATIONAL: branch-pinned sources aging past upstream HEAD (incl. the AP2
              reference pin) and release-branch-past-tag advances — printed, rc unchanged."""
    from datetime import date as _date
    today = today or _date.today()
    if not GH:
        print("sources-age: FAIL — gh not found (set GH_BIN, or install gh on PATH / a known "
              "path); tag identities cannot be verified.")
        return 2
    lock = json.loads(LOCK.read_text())
    rc = 0

    # --- TAG IDENTITY (fatal class) ---
    tags = tag_entries(lock)
    idents = fetch_tag_identities(tags) if tags else {}
    missing = [e["key"] for e in tags if e["key"] not in idents]
    if missing:
        print(f"sources-age: FAIL — could not fetch the tag identity of {', '.join(missing)} "
              f"(offline / API error); the pins are unverified this run.")
        return 2
    moves = load_known_tag_moves()
    for m in stale_acknowledgements(moves, lock):
        print(f"sources-age: FAIL — stale acknowledgement in known_tag_moves.json: {m.get('tag')} "
              f"{m.get('from')} → {m.get('to')} is already the pinned commit (re-pinned); delete the entry.")
        rc = 1
    for f in evaluate_tag_identity(tags, idents):
        line = (f"TAG MOVED {f['tag']}: locked {f['from']} → {f['to']} "
                f"(tag object {f['tag_object']}, tagger {(f.get('tagger_date') or 'n/a')[:10]})")
        ack = acknowledged_move(f, moves, today)
        if ack:
            print(f"sources-age: {line} — acknowledged (decision {ack.get('decision')}, "
                  f"review_by {ack.get('review_by')})")
        else:
            print(f"sources-age: FAIL — {line} — the pinned artifact is no longer what the "
                  f"published tag names; acknowledge it in known_tag_moves.json (decision 3) "
                  f"or re-pin deliberately.")
            rc = 1
    if tags and not any(evaluate_tag_identity(tags, idents)):
        print(f"sources-age: OK — all {len(tags)} pinned spec tag(s) still carry their locked "
              f"identity (tag object + dereferenced commit).")

    # --- PACKAGE REGISTRY DRIFT (fatal class) ---
    # Same severity as a tag move, and for the same reason: an acknowledgement judged
    # against a stale record is an acknowledgement nobody verified.
    recorded = recorded_registry_versions()
    if recorded:
        drift = evaluate_registry_drift(recorded, fetch_registry_versions(recorded))
        unreachable = [f for f in drift if f.get("unreachable")]
        if unreachable:
            print("sources-age: FAIL — could not read "
                  f"{', '.join(f['key'] for f in unreachable)} (offline / API error); the "
                  f"recorded published cut is unverified this run.")
            return 2
        for f in drift:
            print(f"sources-age: FAIL — REGISTRY AHEAD {f['key']}: recorded "
                  f"{f['recorded']} but the registry serves {f['live']} — re-derive the "
                  f"acknowledgements in known_sdk_drops.json against the new cut and refresh "
                  f"sdk.pypi_latest_observed; until then every expires_on judged against that "
                  f"record is judged against stale data.")
            rc = 1
        if not drift:
            print(f"sources-age: OK — all {len(recorded)} recorded published cut(s) still match "
                  f"the registry ({', '.join(f'{k} {v}' for k, v in sorted(recorded.items()))}).")

    entries = branch_entries(lock)
    rel_entries = tag_release_entries(lock)
    if not entries and not rel_entries:
        print("sources-age: no branch-pinned or release-tracked sources to check.")
        return rc

    upstream = fetch_upstream(entries) if entries else {}
    rel_heads = fetch_release_heads(rel_entries) if rel_entries else {}
    findings = evaluate(entries, upstream, _now_iso()) if upstream else []
    rel_findings = evaluate_release_drift(rel_entries, rel_heads) if rel_heads else []

    # --- branch-staleness (main-pinned sources incl. ap2_reference) ---
    if upstream:
        if not findings:
            print(f"sources-age: OK — all {len(upstream)} branch-pinned source(s) within "
                  f"{THRESHOLD_DAYS} days of upstream HEAD.")
        else:
            print(f"sources-age: ⚠ WARNING — {len(findings)} pinned source(s) are stale "
                  f"(> {THRESHOLD_DAYS} days behind upstream {'/'.join(sorted({f['repo'].split('/')[-1] for f in findings}))} HEAD):")
            for f in findings:
                print(f"  ⚠ {f['key']} ({f['repo']}): pinned {f['pinned_sha']} is ~{f['days_behind']}d "
                      f"behind HEAD {f['head_sha']} — consider a deliberate re-pin + revalidation sweep.")
            print("  (informational: re-pins stay deliberate; this only surfaces silent drift.)")
    else:
        print("sources-age: SKIP — branch-pinned upstream unreachable this run (not a failure).")

    # --- release-branch-past-tag drift (tag-pinned spec versions) ---
    if rel_heads:
        if not rel_findings:
            print(f"sources-age: OK — all {len(rel_heads)} tag-pinned release(s) still at "
                  f"their release-branch HEAD (no post-tag advance).")
        else:
            print(f"sources-age: ⚠ NOTE — {len(rel_findings)} release branch(es) have advanced "
                  f"past their pinned tag (the tag is the release artifact; review whether normative):")
            for f in rel_findings:
                ahead = f"{f['ahead']} commit(s)" if f.get("ahead") is not None else "N commits"
                print(f"  ⚠ {f['key']} ({f['repo']}): tag {f['tag']} pinned at {f['pinned_sha']}; "
                      f"branch {f['release_branch']} advanced {ahead} to {f['head_sha']} — "
                      f"review whether the new commits are normative; NOT an auto-re-pin.")
            print("  (informational: the pinned tag remains the artifact; this only surfaces branch drift.)")
    elif rel_entries:
        print("sources-age: SKIP — release-branch HEADs unreachable this run (informational class).")
    return rc


# ------------------------------------------------------------------------------ selftest
def _selftest():
    """Deterministic unit tests on evaluate() — no network. Kill-testable: mutate the
    >= comparison or the sha-equality short-circuit and a case flips."""
    NOW = "2026-07-29T00:00:00+00:00"
    entries = [
        {"key": "schema_validator", "repo": "org/ucp-schema", "ref": "main",
         "pinned_sha": "aaaa1111", "pinned_date": "2026-06-01T00:00:00Z"},
        {"key": "reference_sample_server", "repo": "org/samples", "ref": "main",
         "pinned_sha": "bbbb2222", "pinned_date": "2026-07-20T00:00:00Z"},
        {"key": "official_conformance_suite", "repo": "org/conformance", "ref": "main",
         "pinned_sha": "cccc3333", "pinned_date": "2026-07-01T00:00:00Z"},
    ]
    fails = []

    # Case A: stale — pinned 2026-06-01, upstream HEAD 2026-07-15 (44d) > 21d threshold.
    up = {"schema_validator": {"sha": "zzzz9999", "date": "2026-07-15T00:00:00Z"}}
    r = evaluate([entries[0]], up, NOW, threshold_days=21)
    if not (len(r) == 1 and r[0]["key"] == "schema_validator" and r[0]["days_behind"] == 44):
        fails.append(f"A: expected 1 stale finding at 44d, got {r}")

    # Case B: at-HEAD — pinned sha == upstream sha -> fresh, no finding.
    up = {"schema_validator": {"sha": "aaaa1111", "date": "2026-07-28T00:00:00Z"}}
    r = evaluate([entries[0]], up, NOW, threshold_days=21)
    if r:
        fails.append(f"B: at-HEAD pin must not flag, got {r}")

    # Case C: recently diverged — different sha but only 9 days newer (< threshold) -> no finding.
    up = {"reference_sample_server": {"sha": "yyyy8888", "date": "2026-07-29T00:00:00Z"}}
    r = evaluate([entries[1]], up, NOW, threshold_days=21)
    if r:
        fails.append(f"C: 9-days-behind pin must not flag at 21d threshold, got {r}")

    # Case D: exactly at threshold (28 days) -> flagged (>= boundary).
    up = {"official_conformance_suite": {"sha": "wwww7777", "date": "2026-07-29T00:00:00Z"}}
    r = evaluate([entries[2]], up, NOW, threshold_days=21)
    if not (len(r) == 1 and r[0]["days_behind"] == 28):
        fails.append(f"D: 28-days-behind must flag at 21d threshold, got {r}")

    # Case E: no upstream data (offline) -> skipped, never flagged.
    r = evaluate([entries[0]], {}, NOW, threshold_days=21)
    if r:
        fails.append(f"E: missing upstream data must be skipped, got {r}")

    # Case F: branch_entries() excludes tag-pinned sources (spec versions) and includes
    # main-pinned ones — proves we don't false-warn on deliberate release-tag pins.
    lock = {"sources": {
        "spec": {"versions": {"2026-04-08": {"tag": "v2026-04-08", "commit": "t1"}}},
        "schema_validator": {"repo": "org/ucp-schema", "ref": "main", "commit": "s1",
                             "commit_date": "2026-06-01T00:00:00Z"},
        "reference_sdk": {"repo": "org/python-sdk", "ref": "main", "commit": "d1",
                          "commit_date": "2026-06-01T00:00:00Z"},
    }}
    be = branch_entries(lock)
    keys = {e["key"] for e in be}
    if keys != {"schema_validator", "reference_sdk"}:
        fails.append(f"F: branch_entries must select only main-pinned sources, got {keys}")

    # Case G (P1-12 gap 1): the AP2 reference pin is a branch-pinned (ref main) source,
    # so branch_entries MUST select it and evaluate MUST flag an AP2 upstream move. This
    # is the re-pin trigger the P1-9 self-expiring AP2-defect guard keys to. Kill-test:
    # drop "ap2_reference" from the branch_entries key list and this case flips.
    ap2_lock = {"sources": {
        "spec": {"repo": "org/ucp", "versions": {"2026-04-08": {"tag": "v", "commit": "t1"}}},
        "ap2_reference": {"repo": "google-agentic-commerce/AP2", "ref": "main",
                          "commit": "e1ea56db72a6", "commit_date": "2026-04-29T00:00:00Z"},
    }}
    ap2_be = branch_entries(ap2_lock)
    if not any(e["key"] == "ap2_reference" for e in ap2_be):
        fails.append("G: branch_entries must select ap2_reference (AP2 pin left unwatched)")
    else:
        ap2_entry = [e for e in ap2_be if e["key"] == "ap2_reference"]
        # a NEWER AP2 HEAD (different sha, dated well past our April pin) -> flagged.
        up_moved = {"ap2_reference": {"sha": "cafef00d99", "date": "2026-09-01T00:00:00Z"}}
        r = evaluate(ap2_entry, up_moved, NOW, threshold_days=21)
        if not (len(r) == 1 and r[0]["key"] == "ap2_reference"):
            fails.append(f"G: AP2 upstream move must be flagged, got {r}")
        # AP2 still at the pinned HEAD (upstream quiet) -> fresh, no finding.
        up_same = {"ap2_reference": {"sha": "e1ea56db72a6", "date": "2026-04-29T00:00:00Z"}}
        r2 = evaluate(ap2_entry, up_same, NOW, threshold_days=21)
        if r2:
            fails.append(f"G: AP2 at-HEAD (quiet upstream) must NOT flag, got {r2}")

    # Case H (P1-12 gap 2): a release branch that has advanced past its pinned tag must
    # be surfaced, while a branch still AT its tag (healthy) must NOT. Kill-test: mutate
    # the sha-equality short-circuit in evaluate_release_drift and a sub-case flips.
    rel_lock = {"sources": {"spec": {"repo": "org/ucp", "versions": {
        "2026-01-23": {"tag": "v2026-01-23", "commit": "dcf7eac71fc3",
                       "release_branch": "release/2026-01-23"},
        "2026-04-08": {"tag": "v2026-04-08", "commit": "a2d8bf0b8f5a",
                       "release_branch": "release/2026-04-08"},
        "2026-04-99": {"tag": "v-no-branch", "commit": "deadbeef00"},  # no release_branch -> excluded
    }}}}
    tre = tag_release_entries(rel_lock)
    tre_keys = {e["key"] for e in tre}
    if tre_keys != {"spec/2026-01-23", "spec/2026-04-08"}:
        fails.append(f"H: tag_release_entries must select only release_branch-carrying versions, got {tre_keys}")
    heads = {
        "spec/2026-01-23": {"sha": "e783ffa2eaea", "ahead": 10},   # branch advanced 10 past tag
        "spec/2026-04-08": {"sha": "a2d8bf0b8f5a", "ahead": 0},     # branch == tag (healthy)
    }
    rd = evaluate_release_drift(tre, heads)
    rd_keys = {f["key"] for f in rd}
    if "spec/2026-01-23" not in rd_keys:
        fails.append(f"H: release/2026-01-23 advanced 10 past tag must flag, got {rd}")
    if "spec/2026-04-08" in rd_keys:
        fails.append(f"H: release/2026-04-08 (branch==tag, healthy) must NOT flag, got {rd}")
    got_ahead = next((f["ahead"] for f in rd if f["key"] == "spec/2026-01-23"), None)
    if got_ahead != 10:
        fails.append(f"H: 01-23 finding must carry ahead=10, got {got_ahead}")

    # Case I: release-drift with no upstream data (offline) -> skipped, never flagged.
    rd_off = evaluate_release_drift(tre, {})
    if rd_off:
        fails.append(f"I: missing release-branch data must be skipped, got {rd_off}")

    # ---- D2-03 (PLAN-v3 §2.8): TAG IDENTITY. A spec version is pinned to a release
    # tag; the tag can be re-pointed upstream (v2026-04-08 was, 2026-09-09, ucp#813)
    # or re-tagged onto the same commit. evaluate_tag_identity compares the live
    # dereferenced COMMIT and the TAG OBJECT sha against the lock — never dates.
    tag_lock = {"spec": {"repo": "org/ucp", "versions": {
        "2026-04-08": {"tag": "v2026-04-08", "commit": "a2d8bf0b8f5a6fc790f677899c2c7da0684fe33d",
                       "tag_object_sha": "0ld0bj3c70000000000000000000000000000000"},
        "2026-08-25": {"tag": "v2026-08-25", "commit": "cd78fb38e819de77d9b527d110476eccb876f1bd",
                       "tag_object_sha": "cd78fb38e819de77d9b527d110476eccb876f1bd"},
    }}}
    try:
        te = tag_entries(tag_lock)
        # Case J: moved tag — the live tag object dereferences to a DIFFERENT commit.
        ident = {"spec/2026-04-08": {"tag_object_sha": "ebac9d155805aabd1bab37e78cb893c5a2be8a78",
                                     "tag_object_type": "tag",
                                     "commit": "a25a4a24e738b74c8fa83254448d0666e478f595",
                                     "tagger_date": "2026-04-13T14:51:29Z"}}
        tj = evaluate_tag_identity(te, ident)
        if not (len(tj) == 1 and tj[0]["key"] == "spec/2026-04-08" and tj[0]["from"] == "a2d8bf0b"
                and tj[0]["to"] == "a25a4a24" and tj[0]["tag_object"] == "ebac9d15"):
            fails.append(f"J: moved tag must yield one finding with from/to/tag_object, got {tj}")
        # Case J2 (W0-review V1 — the REAL move shape, 2026-09-10): the lock already records
        # the CURRENT tag object (ebac9d15, as SOURCES.lock.json does today) together with the
        # ORIGINAL pinned commit (a2d8bf0b); live, that same tag object dereferences to
        # a25a4a24. object_moved is False here, so detection rests on commit_moved ALONE —
        # a `commit_moved = False` mutant must red THIS case (case J's old-object fixture lets
        # object_moved mask that mutant, which is why J alone was vacuous for the real move).
        tag_lock_j2 = {"spec": {"repo": "org/ucp", "versions": {
            "2026-04-08": {"tag": "v2026-04-08", "commit": "a2d8bf0b8f5a6fc790f677899c2c7da0684fe33d",
                           "tag_object_sha": "ebac9d155805aabd1bab37e78cb893c5a2be8a78"}}}}
        tj2 = evaluate_tag_identity(tag_entries(tag_lock_j2), ident)   # same live identity as J
        if not (len(tj2) == 1 and tj2[0]["key"] == "spec/2026-04-08" and tj2[0]["from"] == "a2d8bf0b"
                and tj2[0]["to"] == "a25a4a24" and tj2[0]["tag_object"] == "ebac9d15"
                and tj2[0]["tag_object_from"] == "ebac9d15"):
            fails.append(f"J2: same tag object, different dereferenced commit must yield exactly one "
                         f"finding (commit_moved alone), got {tj2}")
        # Case K: unchanged — live object and commit equal the lock -> no finding.
        ident_same = {"spec/2026-08-25": {"tag_object_sha": "cd78fb38e819de77d9b527d110476eccb876f1bd",
                                          "tag_object_type": "commit",
                                          "commit": "cd78fb38e819de77d9b527d110476eccb876f1bd",
                                          "tagger_date": None}}
        tk = evaluate_tag_identity(te, ident_same)
        if tk:
            fails.append(f"K: unchanged tag must not flag, got {tk}")
        # Case K2: SAME commit but a re-tagged (new) tag object -> finding (identity changed).
        ident_retag = {"spec/2026-08-25": {"tag_object_sha": "n3w0bj3c70000000000000000000000000000000",
                                           "tag_object_type": "tag",
                                           "commit": "cd78fb38e819de77d9b527d110476eccb876f1bd",
                                           "tagger_date": "2027-01-01T00:00:00Z"}}
        tk2 = evaluate_tag_identity(te, ident_retag)
        if not (len(tk2) == 1 and tk2[0]["key"] == "spec/2026-08-25" and tk2[0]["to"] == "cd78fb38"
                and tk2[0]["tag_object"] == "n3w0bj3c"):
            fails.append(f"K2: re-tagged object on the same commit must flag, got {tk2}")
        # Case J' (date-blindness): identical shas with a different tagger date -> NO finding.
        ident_date = {"spec/2026-08-25": {**ident_same["spec/2026-08-25"], "tagger_date": "2099-01-01T00:00:00Z"}}
        if evaluate_tag_identity(te, ident_date):
            fails.append("J': a tagger-date change alone must never flag (identity is shas, not dates)")
    except NameError as e:
        fails.append(f"J/K/K2: tag identity functions absent: {e}")
    # Case L: `--check` with no usable gh binary must FAIL rc 2 ("gh not found"), never SKIP rc 0.
    env = dict(os.environ, GH_BIN="/nonexistent/gh")
    pl = subprocess.run([sys.executable, __file__, "--check"], capture_output=True, text=True,
                        env=env, timeout=60)
    if not (pl.returncode == 2 and "FAIL" in pl.stdout and "gh not found" in pl.stdout):
        fails.append(f"L: GH_BIN=/nonexistent --check must exit 2 with 'FAIL — gh not found', got rc "
                     f"{pl.returncode}: {pl.stdout.strip()[:120]!r}")

    # ---- D2-17: acknowledged tag moves (known_tag_moves.json, self-expiring).
    from datetime import date as _date
    today = _date(2026, 9, 10)
    moved = {"key": "spec/2026-04-08", "version": "2026-04-08", "tag": "v2026-04-08",
             "from": "a2d8bf0b", "to": "a25a4a24", "tag_object": "ebac9d15",
             "tag_object_from": "ebac9d15", "tagger_date": "2026-04-13T14:51:29Z"}
    entry = {"tag": "v2026-04-08", "repo": "Universal-Commerce-Protocol/ucp",
             "from": "a2d8bf0b", "to": "a25a4a24", "tag_object": "ebac9d15",
             "decision": 3, "review_by": "2026-10-10", "spec_pin": "a2d8bf0b"}
    # M: moved tag + matching unexpired entry -> acknowledged (rc 0 path)
    if not acknowledged_move(moved, [entry], today):
        fails.append("M: a matching unexpired known_tag_moves entry must acknowledge the move")
    # N: entry `to` differs (a NEW move past the acknowledged one) -> not acknowledged (rc 1)
    if acknowledged_move(moved, [{**entry, "to": "0badf00d"}], today):
        fails.append("N: an entry whose `to` differs must NOT acknowledge (that is a new move)")
    if acknowledged_move(moved, [{**entry, "tag_object": "0badf00d"}], today):
        fails.append("N': an entry whose `tag_object` differs must NOT acknowledge")
    # O: entry expired -> not acknowledged (fail-noisy self-expiry)
    if acknowledged_move(moved, [{**entry, "review_by": "2026-09-09"}], today):
        fails.append("O: an expired entry must NOT acknowledge")
    # P: the REAL file acknowledges the REAL move recorded in the lock (no network:
    # the finding is rebuilt from SOURCES.lock.json's tag_move_observed).
    real_lock = json.loads(LOCK.read_text())
    v0408 = real_lock.get("spec", {}).get("versions", {}).get("2026-04-08") or {}
    obs = v0408.get("tag_move_observed")
    if obs and _same_sha(obs.get("to"), v0408.get("commit")):
        obs = None            # resolved by a re-pin (D2-15): nothing to acknowledge
    if obs:
        real_finding = {"key": "spec/2026-04-08", "version": "2026-04-08", "tag": "v2026-04-08",
                        "from": obs["from"], "to": obs["to"], "tag_object": obs["tag_object"]}
        real = acknowledged_move(real_finding, load_known_tag_moves(), _date.today())
        if not real:
            fails.append(f"P: known_tag_moves.json does not acknowledge the observed move "
                         f"{obs} (file absent, mismatched, or expired) — preflight is red")
        elif real.get("decision") != 3:
            fails.append(f"P: the acknowledgement must cite decision 3, got {real.get('decision')}")

    # Q (D2-15): an acknowledgement whose `to` is ALREADY the lock's commit for that
    # version is STALE — the re-pin resolved the move, the entry must be deleted (an
    # entry left behind would silently pre-acknowledge the NEXT move to the same sha).
    lock_q = {"spec": {"versions": {"2026-04-08": {"tag": "v2026-04-08", "commit": "a25a4a24e738b74c8fa83254448d0666e478f595"}}}}
    try:
        stale = stale_acknowledgements([entry], lock_q)
        if not stale or stale[0].get("tag") != "v2026-04-08":
            fails.append("Q: an entry whose `to` equals the lock's pinned commit must be reported as a stale acknowledgement")
        if stale_acknowledgements([{**entry, "to": "0badf00d"}], lock_q):
            fails.append("Q': an entry whose `to` is not the pinned commit is not stale")
    except NameError as e:
        fails.append(f"Q: stale_acknowledgements absent: {e}")

    # Q'': the REAL known_tag_moves.json holds no stale acknowledgement against the REAL lock
    if stale_acknowledgements(load_known_tag_moves(), real_lock):
        fails.append("Q'': known_tag_moves.json still acknowledges a move the lock has already resolved (delete the entry)")

    # R: PACKAGE REGISTRY DRIFT. A recorded "latest published" observation that has fallen
    #    behind the registry means every acknowledgement expiring on it is judged against
    #    stale data. PyPI published ucp-sdk 20260825.0.0 on 2026-12-04 while the record said
    #    0.5.0, and nothing noticed for four days; this is the control for that.
    try:
        r = evaluate_registry_drift({"pypi:ucp-sdk": "0.5.0"}, {"pypi:ucp-sdk": "20260825.0.0"})
        if not (len(r) == 1 and r[0]["key"] == "pypi:ucp-sdk"
                and r[0]["recorded"] == "0.5.0" and r[0]["live"] == "20260825.0.0"):
            fails.append(f"R: a registry ahead of the record must flag once, got {r}")
        # R2: record equal to live -> clean (the normal, refreshed state)
        if evaluate_registry_drift({"pypi:ucp-sdk": "20260825.0.0"}, {"pypi:ucp-sdk": "20260825.0.0"}):
            fails.append("R2: an up-to-date record must not flag")
        # R3: record AHEAD of live (a yank, or a pre-release we recorded) -> clean, never a
        #     false alarm; the rule is only "our record must not be behind".
        if evaluate_registry_drift({"pypi:ucp-sdk": "20260825.0.0"}, {"pypi:ucp-sdk": "0.5.0"}):
            fails.append("R3: a record ahead of the registry must not flag")
        # R4: a version with a non-numeric segment must not crash the gate
        r4 = evaluate_registry_drift({"pypi:x": "0.0.0.dev0"}, {"pypi:x": "1.0.0"})
        if len(r4) != 1:
            fails.append(f"R4: a dev-suffixed record must still compare, got {r4}")
        # R5: an unreachable registry (live missing the key) is NOT silently green
        r5 = evaluate_registry_drift({"pypi:ucp-sdk": "0.5.0"}, {})
        if not (len(r5) == 1 and r5[0].get("unreachable")):
            fails.append(f"R5: a registry we could not read must be reported, got {r5}")
    except NameError as e:
        fails.append(f"R: evaluate_registry_drift absent: {e}")

    # S: the two record homes MERGE, and known_sdk_drops wins on pypi:ucp-sdk so one value
    #    never has two homes that can disagree.
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        dp, cp = pathlib.Path(td) / "drops.json", pathlib.Path(td) / "cuts.json"
        dp.write_text(json.dumps({"sdk": {"pypi_latest_observed": "9.9.9"}}))
        cp.write_text(json.dumps({"_about": "note", "npm:@x/y": {"observed": "1.2.3"},
                                  "pypi:ucp-sdk": {"observed": "0.0.1"}}))
        got = recorded_registry_versions(drops_path=dp, cuts_path=cp)
        if got != {"npm:@x/y": "1.2.3", "pypi:ucp-sdk": "9.9.9"}:
            fails.append(f"S: merge must take pypi from drops and the rest from cuts, got {got}")
        # S2: a cuts entry with no `observed` is skipped rather than recorded as None
        cp.write_text(json.dumps({"_about": "note", "npm:@x/y": {"note": "no observation yet"}}))
        if recorded_registry_versions(drops_path=dp, cuts_path=cp) != {"pypi:ucp-sdk": "9.9.9"}:
            fails.append("S2: an entry without `observed` must not be recorded")
        # S3: a missing cuts file is not an error, the drops record still stands
        if recorded_registry_versions(drops_path=dp, cuts_path=pathlib.Path(td) / "nope.json") \
                != {"pypi:ucp-sdk": "9.9.9"}:
            fails.append("S3: a missing cuts file must not lose the drops record")

    # T: an UNKNOWN registry scheme must surface as unreachable, never as agreement — a
    #    scheme nobody wrote a fetcher for must not read as `matches the registry`.
    if "zzz" not in REGISTRY_FETCHERS:
        live_t = fetch_registry_versions({"zzz:thing": "1.0.0"})
        if live_t:
            fails.append(f"T: an unknown scheme must fetch nothing, got {live_t}")
        drift_t = evaluate_registry_drift({"zzz:thing": "1.0.0"}, live_t)
        if not (len(drift_t) == 1 and drift_t[0].get("unreachable")):
            fails.append(f"T: an unknown scheme must report unreachable, got {drift_t}")
    # T2: every scheme actually used by the real records HAS a fetcher (else it is invisible)
    for _k in recorded_registry_versions():
        if _k.partition(":")[0] not in REGISTRY_FETCHERS:
            fails.append(f"T2: recorded registry {_k} has no fetcher, so it is never checked")

    if fails:
        print("sources-age selftest: FAIL")
        for f in fails:
            print(f"  ✗ {f}")
        return 1
    print("sources-age selftest: PASS — staleness logic sound "
          "(stale/at-head/recent/boundary/offline/tag-exclusion correct; "
          "AP2 pin watched + release-branch-past-tag drift surfaced).")
    return 0


def main(argv):
    if "--selftest" in argv:
        return _selftest()
    if "--check" in argv:
        return run_check()
    # default: live check (non-fatal)
    return run_check()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
