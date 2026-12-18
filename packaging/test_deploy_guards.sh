#!/usr/bin/env bash
# test_deploy_guards.sh — hermetic kill-tests for packaging/deploy.sh (D5-08): the only
# sanctioned path to spck.dev must REFUSE every unsafe state and must deploy the preview
# branch BEFORE main. Builds a SYNTHETIC git repo (golden_boot_guards._mkroot idiom) with
# stub engine scripts at the exact paths deploy.sh calls, a stub `gh`, a stub `wrangler`
# that records its argv, and a stub smoke fetcher — the real repo, network and Cloudflare
# are never touched. `deploy.sh --selftest` delegates here.
#
#   refusals (exit 3): dirty tree · HEAD != origin/main · gh says the selftest check-run
#   failed · no completed-success selftest run in the SHA's history · a green run under another
#   job name · one-byte-stale coverage.json (step 2) · a red gate (step 3)
#   acceptance: a newer IN-PROGRESS selftest run never masks an older completed-success one
#   order: on a green run the stub wrangler log shows --branch=preview-<sha7> then --branch=main
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY="$HERE/deploy.sh"
FAIL=0; REFUSED=0
ok(){  printf "  \033[32m✓\033[0m %s\n" "$1" >&2; }
bad(){ printf "  \033[31m✗\033[0m %s\n" "$1" >&2; FAIL=1; }

mkroot() {   # $1 = coverage content the STUB matrix regenerates; $2 = committed coverage content
  local d; d="$(mktemp -d)"
  mkdir -p "$d/public" "$d/ops" "$d/packaging/spck_conformance/_bundle" "$d/conformance/coverage" \
           "$d/conformance/agent" "$d/conformance/web" "$d/conformance/ci" "$d/conformance/selfcheck" "$d/bin"
  cp "$DEPLOY" "$d/packaging/deploy.sh"
  cp "$HERE/check_run_verdict.py" "$d/packaging/" 2>/dev/null || true   # the shared check-run reading (absent = red test)
  printf 'exit 0\n' > "$d/packaging/sync_bundle.sh"
  : > "$d/packaging/spck_conformance/_bundle/marker"
  printf '%s' "$2" > "$d/public/coverage.json"
  printf '{"a":1}' > "$d/public/agent-coverage.json"
  printf '{"claims":[]}' > "$d/public/site_claims.json"
  # stub regenerators: matrix writes $1 to --json; agent_matrix writes the committed agent file
  cat > "$d/conformance/coverage/matrix.py" <<PY
import sys
a = sys.argv; out = a[a.index("--json")+1] if "--json" in a else None
open(out, "w").write("""$1""") if out else None
PY
  cat > "$d/conformance/agent/agent_matrix.py" <<'PY'
import sys
a = sys.argv; out = a[a.index("--json")+1] if "--json" in a else None
open(out, "w").write('{"a":1}') if out else None
PY
  for s in conformance/web/sync_site_claims.py conformance/agent/build_demo_data.py conformance/ci/site_gates.py \
           conformance/selfcheck/validate_evidence_class.py conformance/agent/agent_governance.py \
           conformance/ci/validate_known_issues.py; do
    printf 'import sys\nsys.exit(0)\n' > "$d/$s"
  done
  # the step-3 coverage gate is the one stub that can be told to go red (GATE_STUB_FAIL=1)
  printf 'import os,sys\nsys.exit(1 if os.environ.get("GATE_STUB_FAIL") else 0)\n' > "$d/conformance/coverage/coverage_gate.py"
  # stub tools
  cat > "$d/bin/gh" <<'SH'
#!/usr/bin/env bash
# stub gh, two endpoints:
#   `api …/check-runs [--jq EXPR]`            -> a PLANTED check-run history (GH_STUB_MODE)
#   `api …/actions/runs?head_sha=… [--jq …]`  -> a PLANTED workflow-run list (GH_RUNS_MODE)
# both newest first, in GitHub's JSON shape. A `--jq` expression is applied with the real jq,
# so the stub is faithful to `gh api --jq` whichever way deploy.sh asks.
# GH_RUNS_MODE defaults to a successful PUSH run, which is what a UI merge to main produces,
# so every case written before the 2026-10-01 short-circuit keeps its original meaning.
IS_RUNS=0
for a in "$@"; do case "$a" in *actions/runs*) IS_RUNS=1;; esac; done
if [ "$IS_RUNS" = 1 ]; then
  case "${GH_RUNS_MODE:-push-success}" in
    push-success) J='{"total_count":1,"workflow_runs":[{"path":".github/workflows/conformance.yml","name":"conformance-selftest","event":"push","status":"completed","conclusion":"success"}]}';;
    # the hole this closes: main fast-forwarded to a branch head whose only green `selftest`
    # came from a SHORT-CIRCUITED pull_request run, so the suite never ran for this SHA
    pr-only)      J='{"total_count":1,"workflow_runs":[{"path":".github/workflows/conformance.yml","name":"conformance-selftest","event":"pull_request","status":"completed","conclusion":"success"}]}';;
    pr-then-push) J='{"total_count":2,"workflow_runs":[{"path":".github/workflows/conformance.yml","name":"conformance-selftest","event":"pull_request","status":"completed","conclusion":"success"},{"path":".github/workflows/conformance.yml","name":"conformance-selftest","event":"push","status":"completed","conclusion":"success"}]}';;
    push-failure) J='{"total_count":1,"workflow_runs":[{"path":".github/workflows/conformance.yml","name":"conformance-selftest","event":"push","status":"completed","conclusion":"failure"}]}';;
    none)         J='{"total_count":0,"workflow_runs":[]}';;
    *) echo "stub gh: unknown GH_RUNS_MODE '$GH_RUNS_MODE'" >&2; exit 1;;
  esac
else
case "${GH_STUB_MODE:-success}" in
  success)                 J='{"total_count":1,"check_runs":[{"name":"selftest","status":"completed","conclusion":"success"}]}';;
  failure)                 J='{"total_count":1,"check_runs":[{"name":"selftest","status":"completed","conclusion":"failure"}]}';;
  inprogress-then-success) J='{"total_count":2,"check_runs":[{"name":"selftest","status":"in_progress","conclusion":null},{"name":"selftest","status":"completed","conclusion":"success"}]}';;
  inprogress-then-failure) J='{"total_count":2,"check_runs":[{"name":"selftest","status":"in_progress","conclusion":null},{"name":"selftest","status":"completed","conclusion":"failure"}]}';;
  other-job-only)          J='{"total_count":2,"check_runs":[{"name":"action-selftest","status":"completed","conclusion":"success"},{"name":"selftest","status":"completed","conclusion":"failure"}]}';;
  *) echo "stub gh: unknown GH_STUB_MODE '$GH_STUB_MODE'" >&2; exit 1;;
esac
fi
expr=""; prev=""
for a in "$@"; do [ "$prev" = "--jq" ] && expr="$a"; prev="$a"; done
if [ -n "$expr" ]; then echo "$J" | jq -r "$expr"; else echo "$J"; fi
SH
  cat > "$d/bin/wrangler" <<'SH'
#!/usr/bin/env bash
echo "wrangler $*" >> "${WRANGLER_LOG:?}"
for a in "$@"; do case "$a" in --branch=*) b="${a#--branch=}";; esac; done
echo "✨ Deployment complete! Take a peek over at https://${b:-main}.ucp-conformance.pages.dev"
SH
  printf '#!/usr/bin/env bash\necho "{}"\n' > "$d/bin/curl"
  chmod +x "$d/bin/"*
  ( cd "$d" && git init -q && git add -A && git -c user.name=t -c user.email=t@t commit -q -m base \
      && git update-ref refs/remotes/origin/main HEAD )
  echo "$d"
}

run_deploy() {   # $1 root, rest = args; env: GH_STUB_MODE, GATE_STUB_FAIL
  ( cd "$1" && GH_BIN="$1/bin/gh" WRANGLER_BIN="$1/bin/wrangler" SMOKE_BIN="$1/bin/curl" \
      WRANGLER_LOG="$1/wrangler.log" DEPLOY_NO_FETCH=1 CLOUDFLARE_API_TOKEN=stub \
      bash packaging/deploy.sh "${@:2}" 2>&1 )
}

LAST_OUT="$(mktemp)"
expect_refusal() {   # name, root, [env assignments…]; the run's output lands in $LAST_OUT
  local name="$1" root="$2"; shift 2
  local rc
  env "$@" bash -c "$(declare -f run_deploy); run_deploy '$root'" >"$LAST_OUT" 2>&1; rc=$?
  if [ $rc -eq 3 ]; then ok "$name -> exit 3"; REFUSED=$((REFUSED+1)); else bad "$name -> exit $rc (want 3)"; tail -5 "$LAST_OUT" | sed 's/^/      /' >&2; fi
}

echo "deploy.sh kill-tests"
[ -f "$DEPLOY" ] || { bad "packaging/deploy.sh does not exist"; echo; echo "deploy guards: FAIL"; exit 1; }

# 1. dirty tree
D="$(mkroot '{"v":1}' '{"v":1}')"; echo dirty > "$D/public/extra.html"
expect_refusal "dirty working tree" "$D"; rm -rf "$D"

# 2. HEAD != origin/main
D="$(mkroot '{"v":1}' '{"v":1}')"; ( cd "$D" && echo x > note.txt && git add note.txt && git -c user.name=t -c user.email=t@t commit -q -m ahead )
expect_refusal "HEAD is not origin/main" "$D"; rm -rf "$D"

# 3. gh reports the selftest check-run failed
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "selftest check-run = failure (stub gh)" "$D" GH_STUB_MODE=failure; rm -rf "$D"

# 3b. (W1 carry-over, W0-integration §11) a NEWER in-progress selftest run — the push that
#     races a deploy triggers one — must not mask an older completed-success run on the same SHA
D="$(mkroot '{"v":1}' '{"v":1}')"
OUT="$(env GH_STUB_MODE=inprogress-then-success bash -c "$(declare -f run_deploy); run_deploy '$D' --dry-run")"; RC=$?
if [ $RC -eq 0 ]; then ok "in-progress newest run + older completed-success run -> accepted (exit 0)"
else bad "in-progress newest run MASKS the green run -> exit $RC (want 0):"; echo "$OUT" | grep -i "check-run" | sed 's/^/      /' >&2; fi
rm -rf "$D"
# 3c. a history with NO completed-success run is still refused (in-progress newest + failure)
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "in-progress newest run + older FAILURE only (no green run)" "$D" GH_STUB_MODE=inprogress-then-failure; rm -rf "$D"
# 3d. a green run under another job name never counts for `selftest`
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "green 'action-selftest' + failed 'selftest' (name filter)" "$D" GH_STUB_MODE=other-job-only; rm -rf "$D"
# 3e. (F8, 2026-10-01) a green `selftest` whose ONLY run is a pull_request run proves nothing:
#     since the job short-circuits irrelevant pull requests, that green can mean no gate ran.
#     Reachable when main is fast-forwarded on the command line to such a branch head.
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "green selftest but pull_request-only runs (suite may never have executed)" "$D" GH_RUNS_MODE=pr-only; rm -rf "$D"
# 3f. no workflow run at all for the SHA -> refused (fail closed, not fail open)
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "green selftest but NO workflow run for the SHA" "$D" GH_RUNS_MODE=none; rm -rf "$D"
# 3g. a FAILED push run with a green check-run is still not proof the suite passed
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "green selftest but the only push run FAILED" "$D" GH_RUNS_MODE=push-failure; rm -rf "$D"
# 3h. acceptance: a pull_request run PLUS a push run (the normal UI-merge shape) is accepted,
#     so the new guard refuses the hole without refusing the everyday path
D="$(mkroot '{"v":1}' '{"v":1}')"
OUT="$(env GH_RUNS_MODE=pr-then-push bash -c "$(declare -f run_deploy); run_deploy '$D' --dry-run")"; RC=$?
if [ $RC -eq 0 ]; then ok "pull_request run + push run (UI merge shape) -> accepted (exit 0)"
else bad "the suite-executed guard refuses the normal UI-merge shape -> exit $RC (want 0):"; echo "$OUT" | grep -iE "suite|run" | sed 's/^/      /' >&2; fi
rm -rf "$D"

# 4. one-byte-stale coverage.json -> refused AT STEP 2
D="$(mkroot '{"v":1}' '{"v":2}')"
expect_refusal "one-byte-stale public/coverage.json" "$D"
grep -q "step 2" "$LAST_OUT" && ok "…refused at step 2 (site exports)" || bad "stale export not attributed to step 2"; rm -rf "$D"

# 5. a red gate -> refused at step 3
D="$(mkroot '{"v":1}' '{"v":1}')"
expect_refusal "red gate (stub coverage gate exits 1)" "$D" GATE_STUB_FAIL=1
grep -q "step 3" "$LAST_OUT" && ok "…refused at step 3 (gates)" || bad "red gate not attributed to step 3"; rm -rf "$D"

# 6. green run: preview BEFORE main, log appended
D="$(mkroot '{"v":1}' '{"v":1}')"
OUT="$(run_deploy "$D")"; RC=$?
SHA7="$(cd "$D" && git rev-parse --short=7 HEAD)"
if [ $RC -eq 0 ]; then ok "green synthetic repo -> exit 0"; else bad "green run exit $RC"; echo "$OUT" | tail -8 | sed 's/^/      /'; fi
ORDER_OK=0
if [ -f "$D/wrangler.log" ]; then
  L1="$(grep -n "pages deploy" "$D/wrangler.log" | sed -n 1p)"; L2="$(grep -n "pages deploy" "$D/wrangler.log" | sed -n 2p)"
  if echo "$L1" | grep -q -- "--branch=preview-$SHA7" && echo "$L2" | grep -q -- "--branch=main"; then ORDER_OK=1; fi
fi
[ $ORDER_OK -eq 1 ] && ok "wrangler order: --branch=preview-$SHA7 then --branch=main" || { bad "preview→main order not observed:"; cat "$D/wrangler.log" 2>/dev/null | sed 's/^/      /'; }
grep -q "$SHA7" "$D/ops/DEPLOY_LOG.md" 2>/dev/null && ok "ops/DEPLOY_LOG.md records $SHA7" || bad "deploy log not written"
rm -rf "$D"

rm -f "$LAST_OUT"
# ── --suite-ran must be scoped to the SUITE's workflow ───────────────────────
# deploy.sh step 4 and release_guards.sh guard 1c ask "did the suite actually run"
# by reading actions/runs?head_sha=<sha>, which returns EVERY workflow for that SHA:
# conformance-selftest, nightly and release. The reading only required a
# completed-success run whose event is not pull_request, so a green `nightly`
# satisfied it while the suite itself had only a (possibly short-circuited)
# pull_request run. Harmless only while the nightly is permanently red, which is not
# a guarantee. These cases pin the scope. Nothing exercised --suite-ran before.
sr(){ printf '%s' "$1" | python3 "$HERE/check_run_verdict.py" --suite-ran 2>/dev/null | tail -1; }
CONF='"path":".github/workflows/conformance.yml","name":"conformance-selftest"'
NIGHT='"path":".github/workflows/nightly.yml","name":"nightly"'

v="$(sr '{"workflow_runs":[{'"$NIGHT"',"event":"schedule","status":"completed","conclusion":"success"}]}')"
if [ "$v" != "ran" ]; then ok "a green nightly alone is not proof the suite ran (got '$v')"; else bad "a green nightly alone read as 'ran' — any non-PR workflow satisfies the guard"; fi

v="$(sr '{"workflow_runs":[{'"$NIGHT"',"event":"schedule","status":"completed","conclusion":"success"},{'"$CONF"',"event":"pull_request","status":"completed","conclusion":"success"}]}')"
if [ "$v" != "ran" ]; then ok "nightly green + suite only on pull_request is not proof (got '$v')"; else bad "nightly green masked a pull_request-only suite run — read as 'ran'"; fi

v="$(sr '{"workflow_runs":[{'"$CONF"',"event":"push","status":"completed","conclusion":"success"}]}')"
if [ "$v" = "ran" ]; then ok "a green push run of the suite workflow is proof it ran"; else bad "a green push run of conformance.yml was not accepted (got '$v')"; fi

v="$(sr '{"workflow_runs":[{'"$CONF"',"event":"schedule","status":"completed","conclusion":"success"}]}')"
if [ "$v" = "ran" ]; then ok "a green scheduled run of the suite workflow is proof it ran"; else bad "a green schedule run of conformance.yml was not accepted (got '$v')"; fi

# ── the DEFAULT wrangler invocation must be non-interactive ──────────────────
# Every case above overrides WRANGLER_BIN with a stub, so the DEFAULT on line 36 is
# the one thing this file never exercised, and that is where the bug lived: a bare
# `npx wrangler@latest` prompts to install a version it has not cached, and npx
# answers a non-interactive shell by failing. On 2026-12-18 that refused step 5 with
# only a Node version hint in the captured tail, so the cause was invisible. The
# default has to be runnable with no human at the keyboard.
WDEF="$(sed -n 's/^WRANGLER="${WRANGLER_BIN:-\(.*\)}"$/\1/p' "$HERE/deploy.sh")"
if [ -z "$WDEF" ]; then
  bad "cannot read the default WRANGLER from deploy.sh (the assertion below is vacuous)"
elif printf '%s' "$WDEF" | grep -q '\bnpx\b' && ! printf '%s' "$WDEF" | grep -q -- '--yes'; then
  bad "default WRANGLER is '$WDEF': npx without --yes blocks on an install prompt"
else
  ok "default WRANGLER is non-interactive ('$WDEF')"
fi
# and it must be pinned, so a wrangler release cannot change a deploy with nothing committed
if printf '%s' "$WDEF" | grep -q '@latest'; then
  bad "default WRANGLER is '$WDEF': @latest lets a wrangler release change a deploy with nothing committed"
else
  ok "default WRANGLER is pinned, not @latest"
fi

echo
if [ $FAIL -eq 0 ]; then
  echo "deploy guards: $REFUSED refuse correctly · in-progress never masks green · order preview→main asserted · PASS"; exit 0
else
  echo "deploy guards: $REFUSED refuse correctly · FAIL"; exit 1
fi
