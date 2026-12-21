#!/usr/bin/env python3
"""
private_tree_gate.py: the `private-tree` gate. This PUBLIC repository must not carry
the private ops/ tree, as files or as a gitlink, in the index, in HEAD, or in the
history of any ref.

WHY A GATE AND NOT ONLY A HOOK. ops/ is a separate private repository
(vishkaty/spck-ops) mounted inside this working tree and ignored here, holding the
upstream register, the decision records and the filing notes. Hooks refuse to commit
it and refuse to push it, and both are installed. But a pre-commit hook does not run
on a merge, a cherry-pick, a rebase, a fast-forward, `git commit --amend`,
`--no-verify`, or a merge performed on GitHub. Those 7 paths were each demonstrated on
2026-12-18 to land an ops path with the pre-commit hook active. A gate over the
tracked tree sees the result of all of them, whichever one was used.

WHAT IT CHECKS, three listings, because each answers a question the others cannot:
  1. the INDEX (`git ls-files --cached`): what a commit made right now would contain.
  2. HEAD (`git ls-tree -r HEAD`): what the current branch would push.
  3. ALL REFS (`git rev-list --all -- <pathspec>`): any commit reachable from any
     branch, tag or remote ref whose change touches the private tree, at any depth
     in history.

Listing 3 exists because of a real incident and is the only one that would have
caught it. On 2026-12-18 a branch sweep preserved 61 deleted branches as
`archive/2026-12-18/*` tags and pushed them to the public remote. One tag carried
`ops/tools/daily_status_email.py`, which was public and fetchable until 2026-12-19.
The index and HEAD were both clean for the whole of that window, because the leak had
been committed months earlier on a branch and only ever left as a TAG. A check of the
index or HEAD could never have seen it.

WHERE THIS GATE DOES AND DOES NOT RUN. It has no skip code, so when the suite runs it,
it runs. Whether CI runs it at all is decided elsewhere: the workflow scope step in
.github/workflows/conformance.yml matches changed files against a watched list that
does not include ops/, so a pull request touching only ops/ short circuits with no
gate executed, and the push paths filter does not list ops/** either. A separate
workflow with no paths filter covers that case; without it, this gate is a local
preflight control and not a CI one. Preflight always reaches it.

Matching for listings 1 and 2 is done in Python rather than with a git pathspec, so
that the rule is one readable predicate with its own kill test and both listings are
filtered identically: a path offends when its FIRST component, lowercased, is the
private tree name. That accepts conformance/ci/ops_tool_gate.py and opsfoo.txt, which
are not the private tree, and rejects ops, ops/x and OPS/x, which are. Lowercasing is
not cosmetic: the filesystem where ops/ is mounted is case insensitive, so OPS/ and
ops/ are one directory under two spellings. Listing 3 cannot enumerate paths cheaply
over all of history, so it delegates to the git pathspec `:(top,icase)ops`, which
applies the same rule with git semantics.

Exit 0 = the private tree is absent from all three. 1 = it is present, or git could
not answer. --selftest: hermetic kill tests in scratch repos, including runs with each
predicate excised, so the gate provably can go red.
"""
import argparse
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
PRIVATE_TREE = "ops"
GATE = "private-tree"


def _git(repo, *args):
    """Run git against `repo` and nothing else.

    GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE in the environment override -C, so a
    caller that exported any of them would silently redirect every command here at a
    different repository and the gate would report on the wrong tree. Measured as
    reachable on 2026-12-18. attribution_hook_gate.py pops GIT_DIR for the same reason.
    """
    env = dict(os.environ)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(k, None)
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, env=env)


def _zsplit(out):
    return [p for p in out.split("\0") if p]


def offending(paths, tree=PRIVATE_TREE):
    """The whole rule for listings 1 and 2. A path offends when its first component
    IS the private tree."""
    t = tree.lower()
    return [p for p in paths if p.lower().split("/", 1)[0] == t]


def refs_touching(repo, tree=PRIVATE_TREE):
    """Listing 3: commits reachable from ANY ref whose change touches the private
    tree, at any depth. Raises RuntimeError if git cannot answer."""
    r = _git(repo, "rev-list", "--all", "--", f":(top,icase){tree}")
    if r.returncode != 0:
        raise RuntimeError(f"git rev-list failed: {r.stderr.strip()[:200]}")
    return r.stdout.split()


def reach(repo):
    """How much history listing 3 could actually see: (refs, shallow).

    A default CI checkout is depth 1, one branch, no tags, so `rev-list --all` walks
    almost nothing and listing 3 reports 0 for a repo it never looked at. That is a
    vacuous green, which is the exact failure this tree keeps hitting, so the reach is
    printed next to the verdict every time rather than assumed. The authoritative run
    is .github/workflows/private-tree.yml, which checks out with fetch-depth 0."""
    n = len([x for x in _git(repo, "for-each-ref", "--format=%(refname)").stdout.split()
             if x])
    shallow = _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    return n, shallow


def tracked_paths(repo):
    """(index_paths, head_paths). Raises RuntimeError if git cannot answer, because an
    empty listing reads identically whether the tree is clean or the command failed."""
    r = _git(repo, "ls-files", "--cached", "-z")
    if r.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {r.stderr.strip()[:200]}")
    index = _zsplit(r.stdout)
    # An unborn HEAD is legitimate only in a repo with no commits at all. Treating
    # every rev-parse failure as unborn would fail OPEN on a corrupt ref, so the
    # unborn case has to be proved rather than assumed.
    if _git(repo, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        if _git(repo, "rev-list", "--all", "--max-count=1").stdout.strip():
            raise RuntimeError("HEAD does not resolve but this repo has commits, so "
                               "the HEAD listing cannot be trusted")
        return index, []
    t = _git(repo, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    if t.returncode != 0:
        raise RuntimeError(f"git ls-tree failed: {t.stderr.strip()[:200]}")
    return index, _zsplit(t.stdout)


def run(repo=ROOT):
    try:
        index, head = tracked_paths(repo)
        refs = refs_touching(repo)
    except RuntimeError as e:
        print(f"✗ FAIL {GATE}: {e}")
        print(f"✗ FAIL {GATE}: refusing rather than reporting on a tree it could not read")
        return 1
    bad_index, bad_head = offending(index), offending(head)
    nrefs, shallow = reach(repo)
    if not bad_index and not bad_head and not refs:
        note = ""
        if shallow or nrefs <= 1:
            note = (f". NOTE: this clone is {'shallow' if shallow else 'single-ref'} "
                    f"({nrefs} ref(s)), so the all-refs listing saw almost no history "
                    f"and proves little here; the authoritative run is the paths-free "
                    f"private-tree workflow, which checks out with fetch-depth 0")
        print(f"✓ PASS {GATE}: {PRIVATE_TREE}/ is absent from the index, from HEAD and "
              f"from the history of every ref ({len(index)} path(s) in the index, "
              f"{len(head)} in HEAD, 0 commit(s) touching {PRIVATE_TREE}/ across "
              f"{nrefs} ref(s)){note}")
        return 0
    for where, bad in (("the index", bad_index), ("HEAD", bad_head)):
        for p in bad[:20]:
            print(f"  ✗ {where}: {p}")
        if len(bad) > 20:
            print(f"  ✗ {where}: ... and {len(bad) - 20} more")
    for sha in refs[:20]:
        print(f"  ✗ reachable from a ref: commit {sha}")
    if len(refs) > 20:
        print(f"  ✗ ... and {len(refs) - 20} more commit(s)")
    print(f"✗ FAIL {GATE}: the PRIVATE {PRIVATE_TREE}/ tree is present in this public "
          f"repository ({len(bad_index)} path(s) in the index, {len(bad_head)} in HEAD, "
          f"{len(refs)} commit(s) reachable from a ref). It holds the register, the "
          f"decision records and the filing notes. For the index, remove it with "
          f"`git rm --cached -r {PRIVATE_TREE}` and commit that work from inside "
          f"{PRIVATE_TREE}/ instead (bash ops/sync.sh). For a ref, keep the ref as a "
          f"bundle under ops/archive/ and delete it; if it has been pushed, that needs "
          f"an owner decision, because deleting a published ref removes the content "
          f"from discovery and not from existence.")
    return 1


def _mkrepo(where):
    where.mkdir(parents=True, exist_ok=True)
    assert _git(where, "init", "-q", "-b", "main").returncode == 0, "git init failed"
    _git(where, "config", "user.email", "t@t")
    _git(where, "config", "user.name", "t")
    _git(where, "config", "commit.gpgsign", "false")
    return where


def _commit(repo, rel, text, force=False):
    """Plant a commit and PROVE it landed. Without the assertions a failed plant
    leaves the scratch repo clean, and every case that expects a leak then passes
    through the index half alone while testing nothing."""
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    a = _git(repo, "add", *(["-f"] if force else []), rel)
    assert a.returncode == 0, f"git add {rel} failed: {a.stderr.strip()[:120]}"
    c = _git(repo, "commit", "-q", "-m", f"add {rel}")
    assert c.returncode == 0, f"git commit {rel} failed: {c.stderr.strip()[:120]}"


def selftest():
    ok = True

    def case(label, got, want):
        nonlocal ok
        good = got == want
        ok &= good
        print(f"  {'✓' if good else '✗'} {label}: {got} (expected {want})")

    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)

        clean = _mkrepo(td / "clean")
        _commit(clean, "README.md", "public\n")
        _commit(clean, "conformance/ci/ops_tool_gate.py", "# not the private tree\n")
        _commit(clean, "opsfoo.txt", "also not\n")
        _commit(clean, "docs/ops/runbook.md", "a nested ops dir is not it\n")
        case("clean repo with 3 decoys", run(clean), 0)

        files = _mkrepo(td / "files")
        _commit(files, "README.md", "public\n")
        _commit(files, "ops/pending-upstream-actions.md", "private\n", force=True)
        case("ops/ tracked as files", run(files), 1)

        upper = _mkrepo(td / "upper")
        _commit(upper, "README.md", "public\n")
        _commit(upper, "OPS/tools/repos.json", "{}\n", force=True)
        case("OPS/ tracked, uppercase", run(upper), 1)

        link = _mkrepo(td / "link")
        _commit(link, "README.md", "public\n")
        inner = _mkrepo(link / "ops")
        _commit(inner, "secret.md", "private\n")
        assert _git(link, "add", "-f", "ops").returncode == 0
        assert _git(link, "commit", "-q", "-m", "gitlink").returncode == 0
        case("ops tracked as a gitlink", run(link), 1)

        hist = _mkrepo(td / "hist")
        _commit(hist, "README.md", "public\n")
        _commit(hist, "ops/secret.md", "private\n", force=True)
        _git(hist, "rm", "-q", "--cached", "-r", "ops")
        idx, head = tracked_paths(hist)
        case("leak in HEAD, cleared from the index", run(hist), 1)
        case("  the index half alone is clean", len(offending(idx)), 0)
        case("  the HEAD half sees it", len(offending(head)), 1)

        # THE 2026-12-18 INCIDENT, reproduced: the leak lives only on a TAG, and both
        # the index and HEAD are clean. This is what listing 3 is for.
        tagonly = _mkrepo(td / "tagonly")
        _commit(tagonly, "README.md", "public\n")
        _commit(tagonly, "ops/daily_status_email.py", "CF_ACCT = 'x'\n", force=True)
        assert _git(tagonly, "tag", "archive/2026-12-18/lane/p1-ci-guardrails").returncode == 0
        assert _git(tagonly, "reset", "-q", "--hard", "HEAD~1").returncode == 0
        i2, h2 = tracked_paths(tagonly)
        case("tag-only leak: index is clean", len(offending(i2)), 0)
        case("tag-only leak: HEAD is clean", len(offending(h2)), 0)
        case("tag-only leak: all-refs listing sees it", len(refs_touching(tagonly)) > 0, True)
        case("tag-only leak: the gate goes RED", run(tagonly), 1)

        # a leak that is STAGED and not committed, which no ref can reach. This is
        # the only shape `offending` alone catches, so it is the one that can prove
        # `offending` is necessary. A committed leak is caught twice over, by the
        # index predicate AND by the all-refs listing, which is why excising one
        # predicate does not hide it: the first version of this kill test used the
        # committed case and failed for exactly that reason.
        staged = _mkrepo(td / "staged")
        _commit(staged, "README.md", "public\n")
        (staged / "ops").mkdir()
        (staged / "ops" / "s.md").write_text("private\n", encoding="utf-8")
        assert _git(staged, "add", "-f", "ops/s.md").returncode == 0
        case("staged-only leak: no ref reaches it", len(refs_touching(staged)), 0)
        case("staged-only leak: the gate goes RED", run(staged), 1)

        # KILL TESTS: excise each predicate in turn, against the leak only that
        # predicate can see, and confirm it stops being seen.
        real_off = globals()["offending"]
        try:
            globals()["offending"] = lambda paths, tree=PRIVATE_TREE: []
            case("index predicate excised: the STAGED leak goes UNSEEN", run(staged), 0)
        finally:
            globals()["offending"] = real_off
        case("index predicate restored: the STAGED leak is seen", run(staged), 1)

        real_refs = globals()["refs_touching"]
        try:
            globals()["refs_touching"] = lambda repo, tree=PRIVATE_TREE: []
            case("all-refs excised: the TAG leak goes UNSEEN", run(tagonly), 0)
        finally:
            globals()["refs_touching"] = real_refs
        case("all-refs restored: the TAG leak is seen", run(tagonly), 1)

        case("offending() rejects the decoys",
             offending(["opsfoo.txt", "conformance/ci/ops_tool_gate.py",
                        "docs/ops/runbook.md", "operations/x"]), [])
        case("offending() catches every spelling",
             offending(["ops", "ops/x", "OPS/y", "Ops/z/w"]),
             ["ops", "ops/x", "OPS/y", "Ops/z/w"])

        # an unborn HEAD is legitimate, and the index half still applies
        unborn = _mkrepo(td / "unborn")
        (unborn / "ops").mkdir()
        (unborn / "ops" / "s.md").write_text("private\n", encoding="utf-8")
        _git(unborn, "add", "-f", "ops/s.md")
        case("unborn HEAD, staged leak, caught by the index", run(unborn), 1)
        unborn2 = _mkrepo(td / "unborn2")
        case("unborn HEAD, nothing staged, is clean", run(unborn2), 0)

        # git failure must fail CLOSED. The directory is CREATED so this tests a real
        # non-repo rather than a missing path, which is a different error.
        notrepo = td / "not-a-repo"
        notrepo.mkdir()
        case("an existing non-repo directory fails closed", run(notrepo), 1)

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--selftest", action="store_true", help="hermetic kill tests")
    ap.add_argument("--repo", default=str(ROOT), help="repo to check (default: this clone)")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    return run(pathlib.Path(a.repo))


if __name__ == "__main__":
    sys.exit(main())
