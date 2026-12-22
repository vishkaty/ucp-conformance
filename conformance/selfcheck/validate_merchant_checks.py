#!/usr/bin/env python3
"""
validate_merchant_checks.py — the REFERENCE GATE for the merchant-agnostic suite.

The merchant runner (checks/merchant.py) trusts each MCheck to be *sound*: a
clean-pass means the server really satisfies the requirement, and a deviation is a
real defect — never an artifact of a mis-built check (e.g. asserting a response has
fulfillment when the request never asked for it).

This gate proves that soundness the only honest way: run every merchant check against
the KNOWN-GOOD reference server (Flower Shop, spec 2026-01-23) and require each one to
BOTH clean-pass AND be kill_safe (its mutations all caught). A check that deviates on
the reference is broken (a false-deviation generator); a check that isn't kill_safe
can false-PASS. Either fails this gate, so it can never reach a real merchant.

Run (reference server must be live on :8182):
    python3 conformance/selfcheck/validate_merchant_checks.py [--server http://localhost:8182]
    ... --golden golden-0825 --server http://localhost:8197 \
        --expected-skips conformance/checks/expected_skips_golden_0825.json     # D1-10
Exit 0 = every merchant check is sound; 1 = a broken/weak check (blocks release).

D1-10 (C2, PLAN-v3 §2.3): with --expected-skips FILE every skip is graded against the
golden's PINNED population {id: class}: an unexplained skip, a pinned id that ran, a class
change, an expired review_by or a spec_pin drift fails the gate — skip-inflation cannot
hollow a merchant gate on any golden. One file per GOLDENS entry (per served version for
`controlled`), each a clocked register in coverage/expiry_registers.json.
"""
import sys, json, argparse, pathlib
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[0] / "checks"))
sys.path.insert(0, str(HERE))
import merchant_checks                                   # noqa: E402
from merchant_checks import skip_class                   # noqa: E402
from merchant import MerchantCtx, discover               # noqa: E402
from engine import CLEAN                                  # noqa: E402
SOURCES_LOCK = HERE.parents[1] / "conformance" / "SOURCES.lock.json"

# The reference server (Flower Shop) seeded data — the fixed, known-good target.
# Doubles as the canonical example of the --config schema a real merchant supplies.
def _pay(token, last, handler="mock_payment_handler"):
    """`handler` must be an id the golden ADVERTISES: the flower reference seeds
    mock_payment_handler; the controlled fixture advertises spck_tokenpay and
    (PAY-014) rejects completions naming an unadvertised handler."""
    return {"payment": {"instruments": [{"id": "instr_" + last, "handler_id": handler,
        "type": "card", "display": {"brand": "Visa", "last_digits": last},
        "credential": {"type": "token", "token": token},
        "billing_address": {"street_address": "123 Main St", "address_locality": "Anytown",
            "address_region": "CA", "address_country": "US", "postal_code": "12345"}}]},
        "risk_signals": {}}

REF_CONFIG = {
    "product_id": "bouquet_roses", "currency": "USD",
    "payment_handlers": [{"id": "google_pay", "name": "google.pay", "version": "2026-01-23",
        "spec": "https://example.com/spec", "config_schema": "https://example.com/schema",
        "instrument_schemas": ["https://example.com/is"], "config": {}}],
    "fulfillment_option_id": "std-ship",          # valid option to reach ready_for_complete
    "complete_payment": _pay("success_token", "1234"),   # happy-path completion
    "fail_payment": _pay("fail_token", "0000"),          # known-failing token -> 402
    "out_of_stock_id": "gardenias",               # seeded out-of-stock product -> 4xx
    "discount": {"valid_code": "10OFF", "second_valid_code": "WELCOME20",
                 "invalid_code": "INVALID_CODE",   # seeded codes
                 # The reference matches codes case-insensitively as of samples#128
                 # (db.py: func.upper(Discount.code) == code.upper()), which is our
                 # own merged fix. Declaring it here turns DSC case-insensitivity
                 # from a dormant check into a live regression guard on that fix:
                 # if the reference ever reverts to exact-PK matching, this goes red
                 # instead of quietly reporting not-tested.
                 "case_insensitive": True},
    # WEBHOOK/EVENTS (04-08): the reference delivers order webhooks to the URL in
    # the platform profile named by UCP-Agent (ucp_implementation.py
    # extract_webhook_url) with the FULL order entity as body (samples#140 — our
    # merged fix). Declaring simulate turns webhook.order_created_full_entity from
    # dormant into a live regression guard on that fix
    # (validate_webhook_reference.py proves it clean-pass + kill_safe AND proves
    # the kill direction on the real reference). `signed`/`retries` were flipped
    # ON 2026-08-13 at the samples re-pin to ab78116: the reference now signs
    # order-event webhook deliveries per RFC 9421 (Content-Digest over raw bytes,
    # UCP-Agent on the delivery — the ucp#568 contract) and retries failed
    # deliveries with backoff (our merged samples#169). That flip turns the whole
    # signed/retry check cluster (webhook.signed_rfc9421_verifies, .signed_
    # components, .query_component_signed, .idempotency_key_signed,
    # .ucp_agent_signed, .ucp_agent_header, .retry_failed_delivery) from pinned
    # tripwires into live, kill-safe regression guards graded here — if the
    # reference ever stops signing or retrying, this gate goes red. The
    # validate_webhook_reference tripwire leg that previously pinned the gaps was
    # retired the same day per its own doctrine.
    "webhooks": {"simulate": True, "wait_seconds": 8.0, "signed": True,
                 "retries": True},
}

# Our own controlled merchant fixture (spec 2026-04-08) — the golden for catalog/cart/
# checkout/order, capabilities the official samples don't implement (or don't implement
# at this spec version). See conformance/fixtures/merchant/.
CONTROLLED_CONFIG = {
    "product_id": "teapot_ceramic", "currency": "USD",
    "catalog": {"variant_id": "teapot_ceramic_v1",
                "max_batch": 25,                         # fixture's MAX_LOOKUP_BATCH
                "configurable_product_id": "teacup_glaze",  # option axes Color x Size
                "paginated_query": "*",                  # matches the whole seed catalog
                "paginated_total": 13},                  # len(server.PRODUCTS)
    "complete_payment": _pay("success_token", "1234", "spck_tokenpay"),   # fixture accepts any non-fail token
    "fail_payment": _pay("fail_token", "0000", "spck_tokenpay"),   # seeded failing token -> 402
    "out_of_stock_id": "trivet_cork",       # seeded zero-stock product (04-08: business outcome)
    # CHK-051: the fixture implements the 04-08 two-layer contract — unavailable
    # merchandise is an HTTP-200 business outcome (partial baskets are created
    # without the unavailable line + an item_unavailable message). The official
    # reference still answers 400 there, so REF_CONFIG deliberately omits this
    # key (correctly dormant; flip it the moment upstream adopts the 200 rule).
    "unavailable": {"business_outcome": True},
    "discount": {"valid_code": "10OFF", "second_valid_code": "TEA5",
                 "invalid_code": "NOPE_NOT_A_CODE",      # seeded codes (see server.py)
                 "case_insensitive": True,               # fixture matches codes any-case
                 "rejected_messages": True,              # fixture emits rejection warnings
                 # scenario carts for the 01-23-scoped checks (DSC-010 / DSC-018):
                 "automatic": {"product_id": "teapot_ceramic", "quantity": 2},
                 "item": {"code": "MUGLOVE", "product_id": "mug_enamel", "quantity": 2}},
    "ap2": True,   # 01-23 mode emits ap2.merchant_authorization on checkout responses
    # ORDER area: the fixture serves the TEST-ONLY post-order adjustment hook
    # (POST /testing/orders/{id}/adjust — 04-08 signed semantics, 01-era unsigned
    # log entries) and the 01-era fulfillment-event hook
    # (POST /testing/orders/{id}/fulfill — ORD-009); second product = the surviving
    # line item in the removed-line-item scenario (ORD-002/007/009).
    "order": {"simulate_adjustment": True, "simulate_fulfillment": True,
              "second_product_id": "mug_enamel"},
    # CART area (04-08): a second distinct product so the update-replaces-not-merges
    # probe (CART-017, merchant_checks_04_08_cartupdate.py) can tell a replaced-away
    # line from a legitimately consolidated one. The RECEIVER-tier cart-to-checkout
    # conversion checks (merchant_checks_04_08_receiver.py) also use it as the
    # CONFLICTING checkout-payload product the conversion MUST ignore (CART-001).
    "cart": {"second_product_id": "kettle_copper"},
    # ELIGIBILITY / SIGNALS-ATTRIBUTION area (04-08 receiver tier): reverse-domain
    # eligibility claim values the fixture recognizes/rejects (server.py
    # ELIG_VERIFIABLE / ELIG_UNVERIFIABLE). `verifiable` resolves at completion;
    # `unverifiable` is recognized (surfaces a provisional discount) but fails
    # verification at completion; `unrecognized` is ignored without error. A real
    # merchant supplies claim values its own business logic recognizes/verifies.
    "eligibility": {"verifiable": "com.spck.loyalty_gold",
                    "unverifiable": "com.spck.vip_unverifiable",
                    "unrecognized": "com.spck.unknown_benefit"},
    # WEBHOOK/EVENTS area (04-08): the merchant discovers the platform's order
    # webhook_url from the platform profile named in UCP-Agent and can deliver
    # signed order events to a LOOPBACK receiver. Supplying `simulate` asserts
    # THREE things about the merchant under test (W2-F2/F3, adversarial review):
    #   1. it can reach a local receiver (omit for remote merchants -> honest skip);
    #   2. it delivers within `wait_seconds` (default 8s — order.md pins no
    #      timing, so slow queued delivery needs a wider window);
    #   3. HARNESS CONVENTION: it will fetch a plain-HTTP LOOPBACK platform-profile
    #      URL for this test, a documented carve-out from the HTTPS-only profile
    #      rules (DISC-004 / signatures.md rule 5) that no spec text sanctions —
    #      a strictly-conformant merchant needs the HTTPS harness variant (backlog).
    # `signed` additionally asserts it SIGNS its deliveries per order.md "Webhook
    # Signature Verification" (RFC 9421 headers + UCP-Agent naming the business
    # profile) — gates the ORD-026/027/028 + SIG-014/015/017/027 checks; `retries`
    # asserts it retries a failed delivery within the window (ORD-031). Both are
    # split from `simulate` because the official reference delivers webhooks but
    # implements neither (see merchant_checks_04_08_events._WH_SIGNED/_WH_RETRY).
    "webhooks": {"simulate": True, "wait_seconds": 8.0,
                 "signed": True, "retries": True},
    "totals": {"sublines": True},   # 04-08 mode itemizes the subtotal entry (TOT-017)
    # PAYMENT AREA (04-08 grind): the fixture's seeded handler declaration and the
    # 3DS soft-decline token (escalate_token -> requires_escalation + continue_url).
    # `filtered` (PAY-015): the seeded CONTEXT-SENSITIVE handler (dev.spck.giftpay)
    # is dynamically removed from responses whose cart contains the named product
    # (the fixture's stand-in for "remove BNPL for subscription items").
    "payment": {"handler_key": "dev.spck.tokenpay",
                "handler_id": "spck_tokenpay",
                "escalation_payment": _pay("escalate_token", "9999", "spck_tokenpay"),
                "filtered": {"product_id": "kettle_copper",
                             "handler_key": "dev.spck.giftpay"}},
    # DISCOVERY/VERSIONING (04-08): the fixture publishes a supported_versions map
    # whose URIs serve version-specific LEAF profiles (OVR-009/OVR-010).
    "discovery": {"supported_versions": True},
    # IDEMPOTENCY test hooks (04-08 receiver tier, mint-hook precedent): the
    # fixture can AGE a stored idempotency key (SIG-023 — 24h retention is not
    # observable in one run without moving the server's own clock) and can
    # simulate a storage OUTAGE (SIG-024 — fail closed with 503). A real merchant
    # opts in by exposing the hooks; without them the checks skip honestly.
    "idempotency": {"age_hook": True, "outage_hook": True},
    # negotiation-failure platform profiles (discovery area, 04-08): each URL makes a
    # fetching business exhibit one negotiation error. The fixture recognizes these
    # SEEDED URLs (server.py negotiate_platform simulates the fetch outcome); a real
    # merchant needs config URLs that genuinely exhibit each failure.
    "negotiation": {
        # The fixture resolves the platform profile URL from UCP-Agent, so the
        # profile-URL duties (NEG-005 missing -> 400 invalid_profile_url, DISC-004
        # reject non-HTTPS) are gradeable here. server.py rejects non-loopback
        # http:// with 400 invalid_profile_url. A business that does not fetch
        # profiles omits this key and those checks skip instead of false-flagging.
        "validates_profile_url": True,
        # `harness` asserts the merchant FETCHES a loopback platform profile and
        # negotiates the REAL capability intersection from it (OVR-005/OVR-012 —
        # the same loopback carve-out webhooks.simulate documents). Merchants
        # that cannot reach a local harness omit this -> honest skip.
        "harness": True,
        "unsupported_version_profile_url": "https://spck.dev/fixture/platform/legacy-version.json",
        "incompatible_caps_profile_url": "https://spck.dev/fixture/platform/no-common-caps.json",
        "unreachable_profile_url": "https://spck.dev/fixture/platform/unreachable-profile.json",
        "malformed_profile_url": "https://spck.dev/fixture/platform/malformed-profile.json",
    },
    # RFC 9421 signatures (2026-04-08 signatures.md; SIGNATURES area checks):
    #   responses: the fixture signs every JSON response (ES256, @status +
    #     content-digest + content-type) with the key it publishes in the profile's
    #     signing_keys[].
    #   request_private_jwk: TEST private key (committed on purpose) whose public
    #     part the fixture bakes into TRUSTED_PLATFORM_KEYS — supplying it asserts
    #     the merchant under test verifies ES256-signed requests (SIG-002).
    "signature": {
        "responses": True,
        "request_private_jwk": {
            "kid": "spck-platform-sig-2026", "kty": "EC", "crv": "P-256",
            "x": "fdOWNX6FUcEYKQntKv0Pb0wpcIEV6HrDZK4Ud9oF_rY",
            "y": "-Ie-pMb2OxUqg4GR_B6wObhra9-fRe5YWzWAAv7dNKk",
            "d": "EymkNYgazGbLoD16l-fw7K-C9WNJEIv4hn_RpRgW5xY"},
        # SIG-009: the platform's PREVIOUS signing key, rotated out inside the
        # 7-day grace window — the fixture keeps accepting it (TRUSTED_PLATFORM_
        # KEYS carries its public part as the rotated entry). TEST key, committed
        # on purpose (derived from the fixture's deterministic keygen).
        "rotated_private_jwk": {
            "kid": "spck-platform-sig-2025", "kty": "EC", "crv": "P-256",
            "x": "trOfp-wdZbq4DptegBp30j2ZhfOQktq1xwV9p192Vpo",
            "y": "35f58EZuhhP5adAnylqYQkE0w7PqynX4RH3j0VSUdxY",
            "d": "z1FmQAxm-O1vmNqG99IJpUFWKbDRhRNj7SBiekFKhSU"},
        # SIG-035: a key PUBLISHED in the platform's signing_keys whose algorithm
        # (Ed25519) this merchant does not support — referencing it must yield
        # 400 algorithm_unsupported (resolution succeeds, algorithm cannot).
        "unsupported_alg_kid": "spck-platform-ed25519",
    },
    # OAUTH area (identity-linking): the fixture's registered platform clients and
    # gated operations (server.py OAUTH_CLIENTS / ORDER_*_SCOPES). TEST credentials,
    # committed on purpose. A real merchant supplies its own registered client(s)
    # and the operation(s) its config.scopes gate.
    "identity": {
        # asserts IDL-050's conditional clause (serves native/agent platforms)
        "serves_public_clients": True,
        # public client: token_endpoint_auth 'none' + PKCE S256 (RFC 8252 agent)
        "client_id": "spck-platform-public",
        "redirect_uri": "https://platform.spck.dev/oauth/callback",
        "scopes": ["dev.ucp.shopping.order:read", "dev.ucp.shopping.order:manage"],
        "public_none": True,                 # metadata advertises 'none' (IDL-023)
        # confidential client for the client_secret_basic checks (IDL-024/IDL-007@01)
        "confidential": {"client_id": "spck-platform-confidential",
                         "client_secret": "spck-confidential-secret-2026"},
        # registered loopback redirect — the PORT is ignored at match time (IDL-021)
        "loopback_redirect": "http://127.0.0.1:7777/oauth/cb",
        # an operation gated by ONE scope (identity_required / access checks) and
        # one needing TWO scopes with a strict-subset token (insufficient_scope —
        # proves the challenge lists the FULL set, IDL-047)
        "gated": {"method": "GET", "path": "/orders",
                  "scopes": ["dev.ucp.shopping.order:read"]},
        "gated_multi": {"method": "POST", "path": "/orders/ord_probe/cancel",
                        "scopes": ["dev.ucp.shopping.order:read",
                                   "dev.ucp.shopping.order:manage"],
                        "have_scopes": ["dev.ucp.shopping.order:read"]},
        "continue_url": True,        # 401 bodies carry an onboarding continue_url
        "resource_metadata": True,   # challenges carry resource_metadata (RFC 9728)
        # the fixture exposes POST /testing/oauth/mint (deterministic expired/
        # revoked/foreign-client tokens) so the suite can probe "the business
        # validates the token on every request" (IDL-042 exp/revocation, IDL-025
        # client binding) — a real merchant opts in by exposing the hook.
        "token_mint": True,
        # OVR-006: the platform profile the public client is REGISTERED to act
        # for, plus a conflicting profile no client is bound to — a valid token
        # presented under the conflicting UCP-Agent MUST be rejected.
        "profile_binding": {"registered": "https://spck.dev/agent",
                            "mismatched": "https://intruder.example/platform.json"},
        # 01-era (2026-01-11/01-23) standard scope vocabulary
        "scope_01era": "ucp:scopes:checkout_session",
    },
}

# golden-0825 (conformance/testbed/golden-0825, our own 2026-08-25 reference) is seeded
# from the same flower_shop data, so REF_CONFIG grades it as-is; wire_shapes.py supplies
# the 08-25 request delta (D1-01/D1-02). D1-10 pins its expected-skip population.
# mcp-only-0825 (D1-11): the Shopify-shaped MCP-only 08-25 profile fixture
# (fixtures/profiles/mcp_only_0825.py) — no config: nothing REST-gradeable runs on it, and
# its pinned population says so check by check (expected_skips_mcp_only_0825.json).
# golden-0825's own config (D1-15): REF_CONFIG (same seed data) plus what OUR golden
# implements beyond the official flower reference — D3-04 made it emit the rejected-code
# warning (discount.md#L138-L141), so discount.rejected_via_messages (DSC-007) runs and
# kill-tests here (armed `discount_reject_silent` -> red) instead of skipping needs-config.
GOLDEN_0825_CONFIG = {**REF_CONFIG, "discount": {**REF_CONFIG["discount"], "rejected_messages": True}}
# golden-0825-mcp (D3-10): the same golden through its MCP binding (:8195); its pinned
# skip population is checks/expected_skips_golden_0825_mcp.json (gate mcp-check-0825).
# Same server, same config (W1 integration: GOLDEN_0825_CONFIG, not the plain REF_CONFIG).
GOLDENS = {"flower": REF_CONFIG, "controlled": CONTROLLED_CONFIG, "golden-0825": GOLDEN_0825_CONFIG,
           "mcp-only-0825": {}, "golden-0825-mcp": GOLDEN_0825_CONFIG}

def _write_record(path, golden, server, ctx, ok, broken, weak, ref_defects, skipped, per_id=None):
    """The run record validate_dormancy.py unions (D1-07): which ids RAN on this golden
    (sound, broken, weak or reference-defect — all exercised) and why each other id
    was skipped, in the §2.3 class vocabulary (merchant_checks.skip_class, D1-10);
    plus `per_id` {check_id: {rid: {declared, killed}}} for validate_req_kills.py (D1-12)."""
    ran = sorted(set(ok) | {c for c, _ in broken} | {c for c, _ in weak} | {c for c, _, _ in ref_defects})
    rec = {"golden": golden, "server": server, "served_version": ctx.version,
           "ran": ran, "skipped": {cid: skip_class(st) for cid, st in skipped},
           "per_id": per_id or {}}
    pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(path).write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")


# ---------------------------------------------------------------------------
# D1-10 (C2): the pinned skip population — checks/expected_skips_<golden>.json
#   {golden, version, spec_pin, review_by, clock_tier, expected_skips: {id: class}}
# One file per GOLDENS entry (per served version for `controlled`). The gate reds on:
# an UNEXPLAINED skip (skipped, not pinned), a STALE pin (pinned, but it ran), a CLASS
# mismatch, an EXPIRED review_by, a spec_pin that drifted from SOURCES.lock.json, or a
# file pinned for another golden / served version. Each file is also a clocked entry in
# coverage/expiry_registers.json (`entries: "$"`, moving tier — RV2 T15).
# ---------------------------------------------------------------------------
def load_expected_skips(path):
    d = json.loads(pathlib.Path(path).read_text())
    for k in ("golden", "version", "spec_pin", "review_by", "expected_skips"):
        if k not in d:
            raise ValueError(f"{path}: expected-skips file lacks `{k}`")
    return d


def lock_pins(path=SOURCES_LOCK):
    d = json.loads(pathlib.Path(path).read_text())
    return {v: (e.get("commit") or "")[:8] for v, e in d.get("spec", {}).get("versions", {}).items()}


def evaluate_expected_skips(expected, skipped, ran, *, golden, served_version, today, pins):
    """Pure. expected = the loaded file; skipped = {id: class} observed this run; ran = ids
    that ran. -> (rc, lines, n_pinned, n_unexplained)."""
    from datetime import date
    fails = []
    pop = dict(expected.get("expected_skips") or {})
    if expected.get("golden") != golden:
        fails.append(f"expected-skips file is pinned for golden {expected.get('golden')!r}, "
                     f"this run grades {golden!r}")
    if expected.get("version") != served_version:
        fails.append(f"expected-skips file is pinned for served version {expected.get('version')!r}, "
                     f"the golden serves {served_version!r}")
    rb = str(expected.get("review_by") or "")
    try:
        if date.fromisoformat(rb) < today:
            fails.append(f"expected-skips population expired (review_by {rb} < {today.isoformat()})")
    except ValueError:
        fails.append(f"expected-skips review_by {rb!r} is not an ISO date")
    want = pins.get(served_version)
    if want is None or expected.get("spec_pin") != want:
        fails.append(f"expected-skips spec_pin {expected.get('spec_pin')!r} != SOURCES.lock "
                     f"{want!r} for {served_version} (re-pin means re-review)")
    ran = set(ran)
    unexplained = sorted(cid for cid in skipped if cid not in pop)
    for cid in unexplained:
        fails.append(f"UNEXPLAINED skip: {cid} ({skipped[cid]}) is not in the pinned population")
    for cid in sorted(pop):
        if cid in ran:
            fails.append(f"stale pin: {cid} RAN but is pinned as {pop[cid]} — remove it from the file")
        elif cid not in skipped:
            fails.append(f"stale pin: {cid} is pinned as {pop[cid]} but neither ran nor skipped "
                         f"(check gone?) — regenerate the file deliberately")
        elif skipped[cid] != pop[cid]:
            fails.append(f"skip class mismatch: {cid} skipped as {skipped[cid]}, pinned as {pop[cid]}")
    n_pinned = sum(1 for cid in skipped if cid in pop and skipped[cid] == pop[cid])
    return (1 if fails else 0), fails, n_pinned, len(unexplained)


def generate_expected_skips(golden, served_version, skipped, review_by, pins):
    """The file content for a real run's skip population (generation is deliberate:
    `--write-expected-skips FILE` on a green run; the review_by is the moving tier's)."""
    return {"_about": ("Pinned skip population (D1-10, PLAN-v3 §2.3): the ONLY merchant checks "
                       f"permitted to skip on golden {golden!r} at served version {served_version}, "
                       "each with its reviewed class. validate_merchant_checks.py --expected-skips "
                       "reds on any other skip, a pinned id that runs, a class change, an expired "
                       "review_by or a spec_pin drift. Regenerate DELIBERATELY with "
                       "--write-expected-skips on a green run and re-review the diff."),
            "golden": golden, "version": served_version,
            "spec_pin": pins.get(served_version), "review_by": review_by, "clock_tier": "moving",
            "expected_skips": {cid: skipped[cid] for cid in sorted(skipped)}}


OVR002_MUTANTS = (
    # capability entry missing `spec` (schema present) / missing `schema` (spec present)
    'set:capabilities={"dev.ucp.shopping.checkout":[{"version":"2026-04-08",'
    '"schema":"https://ucp.dev/schemas/shopping/checkout.json"}]}',
    'set:capabilities={"dev.ucp.shopping.checkout":[{"version":"2026-04-08",'
    '"spec":"https://ucp.dev/specification/checkout"}]}',
)


def _ovr002_case():
    """OVR-002 attributed to profile.spec_url_authority at 2026-04-08 AND the predicate
    kills a capability entry missing spec or schema (both OVR002_MUTANTS declared on the
    check and caught); a conformant profile stays CLEAN."""
    import json as _json
    from engine import Resp, CLEAN, DEVIATION, mutate
    chk = next((c for c in merchant_checks.all_checks() if c.id == "profile.spec_url_authority"), None)
    if chk is None:
        print("  ✗ ovr002: check profile.spec_url_authority not found"); return False
    ids = (chk.req_ids_map or {}).get("2026-04-08", list(chk.req_ids))
    attributed = "OVR-002" in ids and "OVR-003" in ids
    print(f"  {'✓' if attributed else '✗'} ovr002: profile.spec_url_authority cites OVR-002 + OVR-003 at 2026-04-08 (got {ids})")
    body = {"version": "2026-04-08",
            "services": {"dev.ucp.shopping": [{"version": "2026-04-08", "transport": "rest",
                                               "endpoint": "https://m.example/ucp",
                                               "spec": "https://ucp.dev/specification/overview",
                                               "schema": "https://ucp.dev/schemas/shopping/service.json"}]},
            "capabilities": {"dev.ucp.shopping.checkout": [{"version": "2026-04-08",
                                                            "spec": "https://ucp.dev/specification/checkout",
                                                            "schema": "https://ucp.dev/schemas/shopping/checkout.json"}]}}
    golden = Resp(200, {"Content-Type": "application/json"}, _json.dumps(body).encode())
    clean = chk.predicate(golden) == CLEAN
    print(f"  {'✓' if clean else '✗'} ovr002: conformant profile (spec+schema on every capability) -> CLEAN")
    ok = attributed and clean
    for m in OVR002_MUTANTS:
        declared = m in chk.mutations
        killed = chk.predicate(mutate(golden, m)) == DEVIATION
        label = "missing spec" if '"schema"' in m and '"spec"' not in m else "missing schema"
        print(f"  {'✓' if declared and killed else '✗'} ovr002: capability entry {label}: "
              f"declared on the check={declared}, killed={killed}")
        ok &= declared and killed
    return ok


def _call_pred_fallback_case():
    """_call_pred must still call a predicate whose signature cannot be introspected.

    It reads the parameter count to decide between p(resp) and p(resp, ctx), and catches
    TypeError/ValueError because not every callable has an introspectable signature (a C
    builtin, a wrapped or partial object). A stdlib line-coverage trace on 2026-12-22
    showed that `except` arm unexecuted by any case here, so the fallback could have been
    broken without a single gate noticing. One callable that raises on introspection
    proves the arm is live and that the single-argument default is taken."""
    from engine import Resp, CLEAN
    import json as _json

    class _NoSignature:
        """inspect.signature consults __signature__ first, so this raises on inspection."""
        def __call__(self, resp):
            return CLEAN

        @property
        def __signature__(self):
            raise ValueError("signature unavailable")

    r = Resp(200, {"Content-Type": "application/json"}, _json.dumps({"ok": 1}).encode())
    try:
        got = merchant_checks._call_pred(_NoSignature(), r, None)
        ok = got == CLEAN
        detail = f"returned {got!r}"
    except Exception as e:                                   # noqa: BLE001 - the point
        ok, detail = False, f"{type(e).__name__}: {e}"
    print(f"  {'✓' if ok else '✗'} call_pred: an un-introspectable predicate is still called "
          f"with one argument ({detail})")
    return ok


def _chk021_binding_case():
    """CHK-021 must stop inheriting CHK-025's verdict (normative-basis-adjudication-
    2026-12-07, FLAG CHECK on CHK-021; docs/LIMITATIONS.md row 30).

    `checkout.complete_order` cites TWO register ids and `kills` splits kill CREDIT
    between them, but the runner appended ONE status for every id, so a 200 whose status
    is `incomplete` or `requires_escalation` redded CHK-021 as well as CHK-025.
    shopping/checkout/index.md L1100-L1107 PERMITS both outcomes and L435-L437 MANDATES
    `incomplete` when an Action prevents acceptance, so a Business doing exactly what the
    spec requires was graded as violating the BINDING -- "Complete Checkout places the
    order via POST /checkout-sessions/{id}/complete" -- which that response satisfies: it
    was served at that verb and path and answered with a checkout object.

    The adjudication offered two remedies. Relaxing the SHARED predicate was tried twice
    on 2026-12-22 and withdrawn both times, because the two ids want DIFFERENT verdicts on
    one response (see the withdrawal note in validate_wire_shapes.py). This is the other
    remedy, per-id verdicts, which is "one check per id" in substance without churning the
    check id that killset_lock, reach_report, review_signoffs and expected_skips all key on.

    CHK-025 is deliberately NOT relaxed here: its own requirement carries an async branch
    outside its quote and is HELD for a requirement rewrite, so its strictness is a
    separate matter. This case pins only that CHK-021 no longer inherits it."""
    import json as _json
    from engine import Resp, CLEAN, DEVIATION, mutate
    chk = next((c for c in merchant_checks.all_checks() if c.id == "checkout.complete_order"), None)
    if chk is None:
        print("  ✗ chk021: check checkout.complete_order not found"); return False

    class _Ctx:
        version = "2026-08-25"
        def __getattr__(self, _n):  # the mutation expander reads optional ctx attrs
            return None
    ctx = _Ctx()

    def R(body):
        return Resp(200, {"Content-Type": "application/json"}, _json.dumps(body).encode())

    order = {"id": "ord_1", "permalink_url": "https://m.example/o/1"}
    completed = R({"id": "co_1", "status": "completed", "order": order})
    # the response index.md L435-L437 MANDATES when an Action blocks completion; `actions`
    # is an OBJECT keyed by reverse-domain Action type (common/types/actions.json), which
    # is the shape the second withdrawn attempt got wrong
    blocked = R({"id": "co_1", "status": "incomplete",
                 "actions": {"dev.ucp.common.payment.three_ds_challenge": [{"id": "a1"}]},
                 "messages": [{"type": "error", "code": "action_required", "content": "3DS",
                               "severity": "recoverable",
                               "path": "$.actions['dev.ucp.common.payment.three_ds_challenge'][0]"}]})
    ok = True

    rids = ["CHK-021", "CHK-025"]
    def verdicts(resp):
        shared = merchant_checks._pred(chk, resp, ctx)
        muts = [merchant_checks._expand_mut(m, ctx) for m in chk.mutations]
        surv = [m for m in muts if merchant_checks._pred(chk, mutate(resp, m), ctx) != DEVIATION]
        raw = [r for r, m in zip(chk.mutations, muts) if m in surv]
        safe = (shared == CLEAN and not surv)
        st = shared if safe else (shared if shared == DEVIATION else merchant_checks.INCONCLUSIVE)
        return merchant_checks.per_id_verdicts(chk, resp, ctx, rids, st, safe, raw)

    v = verdicts(completed)
    both_clean = v["CHK-021"][0] == CLEAN and v["CHK-025"][0] == CLEAN
    ok &= both_clean
    print(f"  {'✓' if both_clean else '✗'} chk021: a conformant COMPLETION is clean for both ids "
          f"(got CHK-021={v['CHK-021'][0]}, CHK-025={v['CHK-025'][0]})")

    v = verdicts(blocked)
    not_inherited = v["CHK-021"][0] != DEVIATION
    ok &= not_inherited
    print(f"  {'✓' if not_inherited else '✗'} chk021: the spec-MANDATED blocked response does NOT "
          f"red CHK-021 (the binding was served) — got {v['CHK-021'][0]}")
    still_025 = v["CHK-025"][0] == DEVIATION
    ok &= still_025
    print(f"  {'✓' if still_025 else '✗'} chk021: CHK-025 is NOT relaxed by this change "
          f"(its requirement rewrite is held) — got {v['CHK-025'][0]}")

    # per-id kill credit must survive the split: each id's own declared mutants kill IT.
    for rid, expect in (("CHK-021", ["status:500", "drop:status"]),
                        ("CHK-025", ['set:status="incomplete"', "drop:order"])):
        declared = (chk.kills or {}).get(rid, [])
        same = sorted(declared) == sorted(expect)
        killed = []
        for m in declared:
            mv = verdicts(mutate(completed, merchant_checks._expand_mut(m, ctx)))
            killed.append(mv[rid][0] == DEVIATION)
        allk = all(killed) and same
        ok &= allk
        print(f"  {'✓' if allk else '✗'} chk021: {rid} is still killed by its own {len(declared)} "
              f"declared mutants (declared matches={same}, killed={killed})")

    # THE RUNNER ITSELF must use per_id_verdicts, not just the helper. Removing the call
    # in run_merchant_checks redded ZERO assertions until this case existed: every
    # assertion above drives the helper directly, so none of them could see the
    # production path. A test that cannot fail when the wiring is excised is decoration.
    # Hermetic, the _kill_safe_report_case pattern: synthetic profile, canned response.
    import sys as _sys, pathlib as _pathlib
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    import merchant as _mrep
    prof = {"ucp": {"version": "2026-04-08",
                    "capabilities": {"dev.ucp.shopping.order": [
                        {"version": "2026-04-08", "spec": "s", "schema": "x"}]},
                    "services": {"dev.ucp.shopping": [
                        {"version": "2026-04-08", "transport": "rest",
                         "endpoint": "https://m.example/ucp"}]}}}
    rctx = _mrep.MerchantCtx("https://m.example", prof, {})
    probe = R({"id": "co_1", "status": "incomplete"})        # binding served, not completed
    split = merchant_checks.MCheck(
        "selfcheck.per_id_split", ["ZZC-001", "ZZC-002"], "MUST",
        lambda c: probe, merchant_checks.p_completed,
        ["status:500", "drop:status"], capability="dev.ucp.shopping.order",
        transport="rest", versions=("2026-04-08",),
        kills={"ZZC-001": ["status:500"], "ZZC-002": ["drop:status"]},
        id_predicates={"ZZC-001": merchant_checks.p_complete_binding})
    rres, _rdet = merchant_checks.run_merchant_checks(rctx, checks=[split])
    by = {r.req_id: r.status for r in rres}
    differ = len(by) == 2 and by.get("ZZC-001") != by.get("ZZC-002")
    ok &= differ
    print(f"  {'✓' if differ else '✗'} chk021: run_merchant_checks gives the two ids DIFFERENT "
          f"verdicts, so the runner really calls per_id_verdicts (got {by})")
    bound_clean = by.get("ZZC-001") == CLEAN
    ok &= bound_clean
    print(f"  {'✓' if bound_clean else '✗'} chk021: through the runner, the id with its own "
          f"predicate is clean on a served-but-not-completed response (got {by.get('ZZC-001')!r})")
    return ok


DSC004_CODE_MUTANT = 'set:discounts={"applied":[{"code":"SAVE10"}]}'


def _dsc004_automatic_case():
    """DSC-004 / DSC-002 — `discount.empty_clears` must NOT red a conformant Business
    that carries an AUTOMATIC discount.

    normative-basis-adjudication-2026-12-07, FLAG CHECK on DSC-004: the graded quote is
    `**Clear codes**: Send empty array "codes": [] to remove all discount codes`
    (shopping/extensions/discount.md L135) — discount CODES, not discounts. The predicate
    `p_disc_cleared` deviated whenever `discounts.applied` held ANY entry afterwards, and
    2026-08-25 states the opposite for automatic discounts:
      discount.md L189  `Appear in `discounts.applied` with `automatic: true` and no `code` field`
      discount.md L191  `Cannot be removed by the platform`
      discount.md L140  `discounts.applied` contains all active discounts (code-based + automatic)
    So a Business with an automatic discount on the probe basket was graded as violating
    a requirement the spec does not state.

    It was also a CONTRADICTION inside this suite: `discount.automatic_not_removable`
    (merchant_checks_04_08_receiver.p_automatic_survives, DSC-013) requires the automatic
    entry to SURVIVE the very `codes: []` update after which p_disc_cleared required
    `applied` to be empty. No server could satisfy both. The last assertion below pins
    that the two predicates now agree on one body.

    The graded clause the text supports: no entry carrying a `code` remains."""
    import json as _json
    from engine import Resp, CLEAN, DEVIATION, mutate
    chk = next((c for c in merchant_checks.all_checks() if c.id == "discount.empty_clears"), None)
    if chk is None:
        print("  ✗ dsc004: check discount.empty_clears not found"); return False
    pred = chk.predicate

    def _resp(applied):
        body = {"id": "co_1", "status": "ready_for_complete",
                "discounts": {"codes": [], "applied": applied}}
        return Resp(200, {"Content-Type": "application/json"}, _json.dumps(body).encode())

    auto_only = _resp([{"automatic": True, "description": "Spring promo", "amount": -500}])
    ok = True

    clean = pred(auto_only) == CLEAN
    ok &= clean
    print(f"  {'✓' if clean else '✗'} dsc004: automatic entry survives codes:[] -> CLEAN "
          f"(discount.md L189/L191 state it cannot be removed)")

    empty = pred(_resp([])) == CLEAN
    ok &= empty
    print(f"  {'✓' if empty else '✗'} dsc004: no applied entries at all -> CLEAN")

    # The overstatement must still be caught: a surviving CODE-bearing entry deviates.
    coded = pred(_resp([{"code": "SAVE10", "amount": -500}])) == DEVIATION
    ok &= coded
    print(f"  {'✓' if coded else '✗'} dsc004: a surviving code-bearing entry -> DEVIATION")

    mixed = pred(_resp([{"automatic": True, "amount": -100},
                        {"code": "SAVE10", "amount": -500}])) == DEVIATION
    ok &= mixed
    print(f"  {'✓' if mixed else '✗'} dsc004: automatic entry plus a surviving code -> DEVIATION")

    # A code-bearing entry that also claims automatic:true is still code-bearing.
    both = pred(_resp([{"code": "SAVE10", "automatic": True}])) == DEVIATION
    ok &= both
    print(f"  {'✓' if both else '✗'} dsc004: entry carrying BOTH code and automatic -> DEVIATION")

    malformed = pred(_resp({"not": "a list"})) == DEVIATION
    ok &= malformed
    print(f"  {'✓' if malformed else '✗'} dsc004: applied that is not a list -> DEVIATION")

    # The two guard branches, added 2026-12-22 after a stdlib line-coverage trace showed
    # them unexecuted by any case here. They are what distinguishes "cleared" from an
    # error or corrupt response, so a check that never exercises them could pass on a
    # 500 or on a body with no checkout object at all.
    err = Resp(500, {"Content-Type": "application/json"}, b'{"error":"boom"}')
    guard_status = pred(err) == DEVIATION
    ok &= guard_status
    print(f"  {'✓' if guard_status else '✗'} dsc004: a non-200 response -> DEVIATION")
    notjson = Resp(200, {"Content-Type": "text/plain"}, b'not json at all')
    guard_body = pred(notjson) == DEVIATION
    ok &= guard_body
    print(f"  {'✓' if guard_body else '✗'} dsc004: a 200 whose body is not a JSON object -> DEVIATION")
    nokeys = Resp(200, {"Content-Type": "application/json"},
                  _json.dumps({"discounts": {"codes": [], "applied": []}}).encode())
    guard_keys = pred(nokeys) == DEVIATION
    ok &= guard_keys
    print(f"  {'✓' if guard_keys else '✗'} dsc004: a 200 with no id/status is not a checkout "
          f"object -> DEVIATION (empty `applied` must not pass on its own)")

    # Adversarial review 2026-12-22: "no code field" alone is a BYPASS. A server can keep
    # the code discount and simply strip or blank `code`. discount.md L189 says an
    # automatic entry carries `automatic: true` AND no `code` field, and
    # source/schemas/shopping/discount.json types `automatic` as a boolean with
    # `default: false` at BOTH pins, so an entry that does not SAY automatic:true is not
    # automatic. A survivor must therefore prove it is automatic, not merely fail to
    # prove it is coded. These four bodies all passed the first version of this fix.
    bypasses = {
        "code field simply removed": [{"title": "SAVE10", "amount": 500}],
        "code blanked to empty string": [{"code": "", "title": "SAVE10", "amount": 500}],
        "code set to null": [{"code": None, "amount": 500}],
        "automatic explicitly false": [{"automatic": False, "title": "10% off", "amount": 500}],
    }
    for label, applied in bypasses.items():
        caught = pred(_resp(applied)) == DEVIATION
        ok &= caught
        print(f"  {'✓' if caught else '✗'} dsc004: BYPASS {label} -> DEVIATION")
    still_ok = pred(_resp([{"automatic": True, "title": "Spring promo", "amount": -500}])) == CLEAN
    ok &= still_ok
    print(f"  {'✓' if still_ok else '✗'} dsc004: a genuine automatic:true entry is still CLEAN")

    # The declared mutant stays killable (kill-rate is the project's contract).
    declared = DSC004_CODE_MUTANT.split("=")[0] + "=" in \
        " ".join(m.split("$DVALID")[0] + "=" if "$DVALID" in m else m for m in chk.mutations)
    killed = pred(mutate(auto_only, DSC004_CODE_MUTANT)) == DEVIATION
    ok &= killed
    print(f"  {'✓' if killed else '✗'} dsc004: declared applied-a-code mutant still killed "
          f"(declared on the check={declared})")

    # The DSC-013 contradiction: both predicates must accept the SAME body.
    sys.path.insert(0, str(HERE.parents[0] / "checks"))
    import merchant_checks_04_08_receiver as _recv
    survives = _recv.p_automatic_survives(auto_only, None) == CLEAN
    agree = survives and clean
    ok &= agree
    print(f"  {'✓' if agree else '✗'} dsc004: p_automatic_survives (DSC-013) and p_disc_cleared "
          f"(DSC-004) now agree on one body (survives={survives}, cleared={clean})")
    return ok


def _expected_skips_cases():
    """D1-10 (C2): the pinned skip population. `--expected-skips FILE` makes every skip on a
    golden a REVIEWED fact: an unexplained skip (not pinned), a stale pin (a pinned id that
    RAN), a class mismatch, an expired review_by or a spec_pin drift each red the gate, so
    skip-inflation can never silently hollow a merchant gate (the 01-23 idiom, generalized
    to every GOLDENS entry). Hermetic: synthetic populations through the pure evaluator."""
    from datetime import date
    ok = True

    def case(label, cond, detail=""):
        nonlocal ok
        print(f"  {'✓' if cond else '✗'} {label}" + ("" if cond else f"  <-- {detail}"))
        ok &= bool(cond)

    today = date(2026, 9, 11)
    pins = {"2026-08-25": "cd78fb38", "2026-04-08": "a2d8bf0b"}
    pinned = {"golden": "golden-0825", "version": "2026-08-25", "spec_pin": "cd78fb38",
              "review_by": "2026-10-11",
              "expected_skips": {"a.one": "version-scoped", "b.two": "needs-config"}}
    try:
        ev = evaluate_expected_skips
    except NameError as e:
        for label in ("(a) unpinned skip -> rc 1", "(b) pinned id that ran -> stale", "(c) class mismatch -> rc 1",
                      "(d) exact match -> rc 0", "(e) review_by past -> rc 1", "(e') spec_pin drift -> rc 1"):
            case(label, False, f"no --expected-skips evaluator ({e})")
        ev = None
    if ev is not None:
        def run(skipped, ran, exp=pinned, golden="golden-0825", served="2026-08-25", t=today, p=pins):
            return ev(exp, skipped, ran, golden=golden, served_version=served, today=t, pins=p)
        rc, lines, n_pinned, n_unexpl = run({"a.one": "version-scoped", "b.two": "needs-config",
                                             "c.three": "capability-not-declared"}, [])
        case("(a) unpinned skip -> rc 1", rc == 1 and n_unexpl == 1 and any("c.three" in l for l in lines), lines)
        rc, lines, _, _ = run({"a.one": "version-scoped"}, ["b.two"])
        case("(b) pinned id that ran -> stale", rc == 1 and any("stale" in l and "b.two" in l for l in lines), lines)
        rc, lines, _, _ = run({"a.one": "capability-not-declared", "b.two": "needs-config"}, [])
        case("(c) class mismatch -> rc 1", rc == 1 and any("class" in l and "a.one" in l for l in lines), lines)
        rc, lines, n_pinned, n_unexpl = run({"a.one": "version-scoped", "b.two": "needs-config"}, [])
        case("(d) exact match -> rc 0", rc == 0 and n_pinned == 2 and n_unexpl == 0, lines)
        rc, lines, _, _ = run({"a.one": "version-scoped", "b.two": "needs-config"}, [],
                              exp={**pinned, "review_by": "2026-09-01"})
        case("(e) review_by past -> rc 1", rc == 1 and any("expired" in l for l in lines), lines)
        rc, lines, _, _ = run({"a.one": "version-scoped", "b.two": "needs-config"}, [],
                              p={"2026-08-25": "deadbeef"})
        case("(e') spec_pin drift -> rc 1", rc == 1 and any("spec_pin" in l for l in lines), lines)
        rc, lines, _, _ = run({"a.one": "version-scoped", "b.two": "needs-config"}, [], golden="flower")
        case("(e'') file pinned for another golden -> rc 1", rc == 1 and any("golden" in l for l in lines), lines)

    # (f) every pinned population is a clocked register entry (RV2 T15): a skip file absent
    # from expiry_registers.json would carry a review_by nobody enforces.
    import glob as _glob
    reg = json.loads((HERE.parents[0] / "coverage" / "expiry_registers.json").read_text())
    registered = {r["file"] for r in reg["registers"]}
    files = sorted(_glob.glob(str(HERE.parents[0] / "checks" / "expected_skips_*.json")))
    rels = [str(pathlib.Path(f).relative_to(HERE.parents[1])) for f in files]
    missing = [r for r in rels if r not in registered]
    case("(f) every checks/expected_skips_*.json is registered in expiry_registers.json",
         files and not missing, f"files={len(files)} missing={missing}")
    # (f') every GOLDENS entry has a pinned population (skip-inflation impossible anywhere)
    gold = {json.loads(pathlib.Path(f).read_text()).get("golden") for f in files}
    case("(f') every GOLDENS entry carries a pinned skip file", set(GOLDENS) <= gold,
         f"GOLDENS={sorted(GOLDENS)} pinned={sorted(g for g in gold if g)}")
    # (g) SUPPORTED_SERVED_VERSIONS = exactly the versions with a pinned skip population
    import merchant
    vers = {json.loads(pathlib.Path(f).read_text()).get("version") for f in files}
    case("(g) merchant.SUPPORTED_SERVED_VERSIONS == versions with a pinned skip population",
         set(merchant.SUPPORTED_SERVED_VERSIONS) == vers and "2026-08-25" in vers,
         f"supported={merchant.SUPPORTED_SERVED_VERSIONS} pinned={sorted(v for v in vers if v)}")
    try:
        has_flag = "--expected-skips" in build_parser()._option_string_actions
    except NameError:
        has_flag = False
    case("main() accepts --expected-skips FILE", has_flag, "no --expected-skips")

    # (h) D1-11 (C2b): the MCP-only 08-25 profile (Shopify shape, L3 N30) is a GOLDENS entry
    # with a pinned NEAR-EMPTY population: every REST check in scope at 08-25 is pinned
    # `transport-not-declared` (never a fake fraction, never a silent skip), the rest
    # `version-scoped`/`capability-not-declared`; exactly the 2 transport-free discovery
    # checks run.
    mcp_file = HERE.parents[0] / "checks" / "expected_skips_mcp_only_0825.json"
    case("(h) GOLDENS carries mcp-only-0825", "mcp-only-0825" in GOLDENS, f"GOLDENS={sorted(GOLDENS)}")
    if mcp_file.is_file():
        mdoc = json.loads(mcp_file.read_text())
        pop = mdoc.get("expected_skips") or {}
        in_scope = [c for c in merchant_checks.all_checks()
                    if not c.versions or "2026-08-25" in c.versions]
        rest = [c.id for c in in_scope if c.transport == "rest"]
        wrong = sorted(cid for cid in rest if pop.get(cid) != "transport-not-declared")
        case("(h) mcp-only-0825: every in-scope REST check pinned transport-not-declared",
             mdoc.get("golden") == "mcp-only-0825" and mdoc.get("version") == "2026-08-25"
             and rest and not wrong, f"golden={mdoc.get('golden')} version={mdoc.get('version')} "
                                     f"rest={len(rest)} not pinned transport-not-declared={wrong[:6]}")
        unpinned = sorted(c.id for c in merchant_checks.all_checks() if c.id not in pop)
        # 226 at D1-11; D1-16a added 10 REST-only 08-25 MChecks (transport-not-declared here);
        # W1 integration (D1-11 x D3-10): D3-10's 11 MCP checks reach this fixture — the 9
        # product-driven ones pin `needs-product` (the fixture has no product config), while
        # discovery.mcp_transport_advertised and mcp.tools_list_core_checkout RUN (the fixture's
        # advertised MCP endpoint answers tools/list) -> 4 run / 245 pinned. 246 since
        # 2026-09-22: discovery.profile_no_redirect_0825 (DISC-002's live 08-25 grader) is a
        # REST check, so it pins transport-not-declared on this MCP-only shape. 248 since
        # 2026-10-27: the two 04-08-locked Phase 5 watches (webhook.platform_webhook_url_
        # validated, signature.idempotency_concurrent_single_result) pin version-scoped here;
        # 252 the same day with the four samples#263 signer-profile watches (also 04-08-locked).
        case("(h) mcp-only-0825: exactly 4 checks run (unpinned), 252 pinned",
             len(unpinned) == 4 and len(pop) == 252, f"run={unpinned} pinned={len(pop)}")
        needs_product = sorted(cid for cid, cls in pop.items() if cls == "needs-product")
        case("(h) mcp-only-0825: the 9 product-driven MCP checks are pinned needs-product",
             len(needs_product) == 9 and all(cid.startswith("mcp.") for cid in needs_product),
             f"needs-product={needs_product}")
        # (h'') the fixture's MCP endpoint answers tools/list with every core checkout tool, so
        # mcp.tools_list_core_checkout is graded (and kill-tested) on the MCP-only shape.
        try:
            sys.path.insert(0, str(HERE.parents[0] / "fixtures" / "profiles"))
            import mcp_only_0825
            import mcp_client
            from merchant_checks_08_25_mcp import CORE_CHECKOUT_TOOLS
            with mcp_only_0825.served() as base:
                res = mcp_client.McpClient(f"{base}/api/ucp/mcp").tools_list()
                names = {t.get("name") for t in ((res.result or {}).get("tools") or []) if isinstance(t, dict)}
            case("(h'') mcp-only-0825 fixture answers MCP tools/list with the core checkout tools",
                 set(CORE_CHECKOUT_TOOLS) <= names, f"status={res.status} tools={sorted(names)}")
        except Exception as e:      # noqa: BLE001 — a selftest case, never a crash
            case("(h'') mcp-only-0825 fixture answers MCP tools/list with the core checkout tools", False, repr(e))
    else:
        case("(h) mcp-only-0825: every in-scope REST check pinned transport-not-declared", False,
             f"no {mcp_file.name}")
        case("(h) mcp-only-0825: exactly 2 checks run (unpinned), 226 pinned", False, f"no {mcp_file.name}")
    try:
        import validate_mcp_only_0825  # noqa: F401 — the hermetic gate (boots the fixture on port 0)
        case("(h) gate validate_mcp_only_0825.py exists", True)
    except ImportError as e:
        case("(h) gate validate_mcp_only_0825.py exists", False, str(e))
    # (i) W1 integration (D1-15 x D5-11): on an UNREVIEWED served version (no pinned population,
    # `support: unreviewed-version`, coverage null) the checks still RUN — "deviations below are
    # real". A check attributed at EVERY reviewed version (versions == V_0825, the C4 conversions)
    # is unscoped there exactly like a versions=None check; only a check whose versions are a
    # proper subset (a version-locked profile.* check) is version-scoped away.
    from types import SimpleNamespace
    import engine
    from engine import CLEAN
    ctx_draft = SimpleNamespace(version="draft", has_rest=True, has_mcp=False, capabilities=set(),
                                product_id="p", config={}, profile={}, shopping_endpoint="http://x", base="http://x")
    def fetch(_ctx):
        return engine.Resp(200, {"Content-Type": "application/json"}, b'{"a": 1}')
    # The predicate must actually READ the response, or `set:a=9` survives and the
    # check is not kill_safe: these two exist to test VERSION SCOPING, and a status
    # of clean-pass is the proxy for "it ran", so the fixture has to be sound or the
    # proxy measures kill-safety instead. (Found when D1 stopped reporting a
    # surviving-mutant check as clean-pass.)
    def _p_a_is_1(r):
        return CLEAN if (r.json or {}).get("a") == 1 else engine.DEVIATION
    unscoped = merchant_checks.MCheck("k.unscoped", ["ZZB-001"], "MUST", fetch, _p_a_is_1, ["set:a=9"],
                                      versions=merchant_checks.V_0825)
    locked = merchant_checks.MCheck("k.locked", ["ZZB-002"], "MUST", fetch, _p_a_is_1, ["set:a=9"],
                                    versions=("2026-04-08",))
    _, det = merchant_checks.run_merchant_checks(ctx_draft, [unscoped, locked])
    st = {c.id: d["status"] for c, d in det}
    case("(i) unreviewed version: a check attributed at every reviewed version RUNS (like versions=None)",
         st.get("k.unscoped") == "clean-pass", f"status={st.get('k.unscoped')!r}")
    case("(i) unreviewed version: a version-locked check is version-scoped away",
         str(st.get("k.locked", "")).startswith("not-applicable (spec draft out of scope)"), f"status={st.get('k.locked')!r}")
    return ok


def _kill_safe_report_case():
    """A check whose injected mutant SURVIVES must not be REPORTED as a pass.

    run_merchant_checks already downgrades the CheckResult to INCONCLUSIVE, so the
    verdict, the exit code and the MUST tally were always right. But the runner
    detail carried the RAW predicate result, and merchant.py reads detail["status"]
    for the PASSED bucket, for checks_summary and for junit_xml, so a check that
    killed none of its mutants was printed under "satisfied & kill-safe" and
    emitted as a bare passing JUnit testcase. That is a false green on the one
    property this suite is named for, and the reference gate below cannot see it:
    it reds `weak` on a golden, so the hole only ever showed against a real
    merchant.

    Hermetic: a synthetic profile as the golden Resp (profile_resp reads
    ctx.profile, never the network), a predicate that is always CLEAN, and one
    declared mutation that cannot change it, so clean == CLEAN and kill_safe is
    False.
    """
    import json as _json, sys as _sys, pathlib as _pathlib
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    from engine import CLEAN as _CLEAN
    import merchant as _mrep

    prof = {"ucp": {"version": "2026-04-08",
                    "capabilities": {"dev.ucp.shopping.checkout": [
                        {"version": "2026-04-08", "spec": "s", "schema": "x"}]},
                    "services": {"dev.ucp.shopping": [
                        {"version": "2026-04-08", "transport": "rest",
                         "endpoint": "https://m.example/ucp"}]}}}
    ctx = _mrep.MerchantCtx("https://m.example", prof, {})
    chk = merchant_checks.MCheck(
        "selfcheck.survivor", ["ZZB-003"], "MUST",
        merchant_checks.profile_resp, lambda r, c=None: _CLEAN,
        ["hset:X-Nope=1"], transport="rest", versions=("2026-04-08",))
    results, detail = merchant_checks.run_merchant_checks(ctx, checks=[chk])

    ok = True
    downgraded = bool(results) and results[0].status != CLEAN and not results[0].kill_safe
    print(f"  {'✓' if downgraded else '✗'} kill_safe_report: verdict downgrades a "
          f"surviving-mutant check (got {results and results[0].status!r}, "
          f"kill_safe={results and results[0].kill_safe})")
    ok &= downgraded

    st = detail[0][1]["status"] if detail else None
    not_passed = st != "clean-pass"
    print(f"  {'✓' if not_passed else '✗'} kill_safe_report: runner detail does NOT "
          f"report it as clean-pass (got {st!r}, kills={detail and detail[0][1].get('kills')})")
    ok &= not_passed

    xml = _mrep.junit_xml(ctx, detail, {})
    case_lines = [l for l in xml.split("\n") if "<testcase" in l]
    bare_pass = bool(case_lines) and case_lines[0].rstrip().endswith("></testcase>")
    print(f"  {'✓' if not bare_pass else '✗'} kill_safe_report: JUnit does NOT emit it "
          f"as a bare passing testcase")
    ok &= not bare_pass
    return ok


def _graded_ids_in_report_case():
    """The report must cite the requirement row GRADED at the server spec version.

    A check can remap its ids per version through req_ids_map (38 check/version
    pairs do). The verdict grades _rids(chk, version), but merchant.py rendered
    c.req_ids, so a 2026-04-08 run named and cited the 01-23-era row. The worked
    example: checkout.retrieve grades CHK-019 ("Get Checkout retrieves current
    state") and printed CHK-002 ("businesses SHOULD provide continue_url"), a
    different requirement of a different strength. Four such checks cite ids with
    no row at that version at all, so their requirement and spec line render blank.
    """
    import sys as _sys, pathlib as _pathlib
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    import merchant as _mrep

    prof = {"ucp": {"version": "2026-04-08",
                    "capabilities": {"dev.ucp.shopping.checkout": [
                        {"version": "2026-04-08", "spec": "s", "schema": "x"}]},
                    "services": {"dev.ucp.shopping": [
                        {"version": "2026-04-08", "transport": "rest",
                         "endpoint": "https://m.example/ucp"}]}}}
    ctx = _mrep.MerchantCtx("https://m.example", prof, {})
    chk = next((c for c in merchant_checks.all_checks() if c.id == "checkout.retrieve"), None)
    if chk is None:
        print("  ✗ graded_ids: checkout.retrieve not found"); return False
    graded = list(merchant_checks._rids(chk, ctx.version))
    printed = list(chk.req_ids)
    remapped = graded != printed
    print(f"  {'✓' if remapped else '✗'} graded_ids: checkout.retrieve remaps at "
          f"2026-04-08 (prints {printed}, grades {graded})")
    detail = [(chk, {"status": "deviation", "kills": "1/1", "kill_safe": True,
                     "survivors": [], "observed": {"status": 200, "body": "{}"}})]
    xml = _mrep.junit_xml(ctx, detail, {})
    line = next((l for l in xml.split("\n") if "<testcase" in l), "")
    names_graded = all(g in line for g in graded)
    names_stale = any(x in line for x in printed if x not in graded)
    ok = remapped and names_graded and not names_stale
    print(f"  {'✓' if names_graded and not names_stale else '✗'} graded_ids: JUnit names "
          f"the graded row, not the remapped-away one (got {line.strip()[:72]})")
    return ok


def _ungraded_deviation_case():
    """A deviation on a check that grades NO row at this version must not cite one.

    Four checks map a version to an empty list in req_ids_map, meaning the verdict
    deliberately grades nothing there: run_merchant_checks appends zero results, so
    the check cannot move the exit code. merchant._graded returned
    `_rids(...) or chk.req_ids`, and the `or` made an empty graded list fall back to
    the authored row, so the report cited DISC-013 at 2026-04-08 where no DISC-013
    row exists, and JUnit emitted <failure message="MUST violated"> for a check the
    run never graded. Eight check/version pairs: discovery.version,
    discovery.reverse_domain_names, negotiation.compatible_version_processed and
    discount.unknown_code_rejected, each at 2026-04-08 and 2026-08-25.
    """
    import sys as _sys, pathlib as _pathlib
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    import merchant as _mrep

    prof = {"ucp": {"version": "2026-04-08",
                    "capabilities": {"dev.ucp.discovery": [
                        {"version": "2026-04-08", "spec": "s", "schema": "x"}]},
                    "services": {"dev.ucp.shopping": [
                        {"version": "2026-04-08", "transport": "rest",
                         "endpoint": "https://m.example/ucp"}]}}}
    ctx = _mrep.MerchantCtx("https://m.example", prof, {})
    chk = next((c for c in merchant_checks.all_checks() if c.id == "discovery.version"), None)
    if chk is None:
        print("  ✗ ungraded: discovery.version not found"); return False
    graded = list(merchant_checks._rids(chk, ctx.version))
    if graded:
        print(f"  ✗ ungraded: fixture no longer grades nothing at 2026-04-08 ({graded})")
        return False
    rendered = list(_mrep._graded(chk, ctx))
    no_fallback = rendered == []
    print(f"  {'✓' if no_fallback else '✗'} ungraded: _graded returns [] rather than the "
          f"authored row (got {rendered}, authored {list(chk.req_ids)})")

    detail = [(chk, {"status": "deviation", "kills": "1/1", "kill_safe": True,
                     "survivors": [], "observed": {"status": 200, "body": "{}"}})]
    xml = _mrep.junit_xml(ctx, detail, {})
    cites_stale = any(x in xml for x in chk.req_ids)
    has_failure = "<failure" in xml
    print(f"  {'✓' if not cites_stale else '✗'} ungraded: JUnit does not cite the ungraded "
          f"row {list(chk.req_ids)}")
    print(f"  {'✓' if not has_failure else '✗'} ungraded: no <failure> for a check the run "
          f"did not grade (it cannot move the exit code)")
    return no_fallback and not cites_stale and not has_failure


def _blank_citation_case():
    """A graded id the register does not carry HERE must say so, not render blank.

    Three shapes of "no requirement to cite" exist, and the first fix only handled
    one. (1) req_ids_map maps the version to an empty list: 8 pairs, the verdict
    grades nothing, rc unaffected. (2) req_ids is empty outright:
    discovery.mcp_transport_advertised at 2026-08-25, same consequence, and it is
    reached only through all_checks(), not merchant_checks.CHECKS, which is why a
    count taken from CHECKS said 8 instead of 9. (3) the graded id is real but has
    NO register row at this version: 45 pairs, 23 at 2026-01-11, 21 at 2026-01-23
    and (until 2026-12-06) discount.multiple_accept_both at 2026-08-25, which remapped
    to DSC-029, a row merged into DSC-006 on 2026-09-10. Shape 3 DOES append results
    and rc goes to 2, so <failure> is correct there; what was wrong is that the
    citation printed as `expected  DSC-029:` with nothing after it.

    The shape-3 vehicle is now SYNTHETIC. It used to be that live defect, so fixing the
    dangling DSC-029 attribution under decision 52 broke this case and the gate redded
    on its own fixture rather than on a defect. A control for "an unregistered id must
    say so" must not depend on one existing: the check below carries an id no register
    carries at any version, so the case holds whether or not a real one is left.
    """
    import sys as _sys, pathlib as _pathlib, io as _io, contextlib as _ctx
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    import merchant as _mrep

    ok = True
    prof = {"ucp": {"version": "2026-08-25",
                    "capabilities": {"dev.ucp.shopping.discount": [
                        {"version": "2026-08-25", "spec": "s", "schema": "x"}],
                        "dev.ucp.discovery": [
                        {"version": "2026-08-25", "spec": "s", "schema": "x"}]},
                    "services": {"dev.ucp.shopping": [
                        {"version": "2026-08-25", "transport": "rest",
                         "endpoint": "https://m.example/ucp"}]}}}
    ctx = _mrep.MerchantCtx("https://m.example", prof, {})
    meta = _mrep.req_meta("2026-08-25")
    allc = {c.id: c for c in merchant_checks.all_checks()}

    # shape 3: a graded id with no row HERE -> honest text AND still a <failure> (rc is 2).
    # Synthetic on purpose (see the docstring): ZZQ-404 is in no register at any version.
    import engine as _engine
    def _fetch(_ctx):
        return _engine.Resp(200, {"Content-Type": "application/json"}, b'{"a": 1}')
    def _pred(r, _ctx):
        return _engine.CLEAN if (r.json or {}).get("a") == 1 else _engine.DEVIATION
    chk = merchant_checks.MCheck("zz.unregistered_citation", ["ZZQ-404"], "MUST", _fetch, _pred,
                                 ["set:a=9"], capability="dev.ucp.shopping.discount",
                                 transport="rest")
    graded = list(merchant_checks._rids(chk, "2026-08-25"))
    assert graded == ["ZZQ-404"], graded
    blank = [x for x in _mrep._citations(graded, meta) if x.get("unregistered")]
    marked = bool(graded) and len(blank) == len(graded)
    print(f"  {'✓' if marked else '✗'} blank_cite: {chk.id if chk else '?'} grades {graded} "
          f"and every row is marked unregistered at 2026-08-25")
    ok &= marked
    detail = [(chk, {"status": "deviation", "kills": "1/1", "kill_safe": True,
                     "survivors": [], "observed": {"status": 200, "body": "{}"}})]
    xml = _mrep.junit_xml(ctx, detail, meta)
    says = "no register row at 2026-08-25" in xml
    still_fails = "<failure" in xml
    print(f"  {'✓' if says else '✗'} blank_cite: JUnit states the missing row rather "
          f"than an empty requirement")
    print(f"  {'✓' if still_fails else '✗'} blank_cite: still a <failure>, because this "
          f"shape does move the exit code")
    ok &= says and still_fails
    buf = _io.StringIO()
    with _ctx.redirect_stdout(buf):
        _mrep.render_deviations(ctx, detail, {"deviations": 1}, meta)
    txt = buf.getvalue()
    text_says = "no register row at 2026-08-25" in txt
    print(f"  {'✓' if text_says else '✗'} blank_cite: the TEXT block states it too "
          f"(got {[l.strip() for l in txt.splitlines() if 'expected' in l][:1]})")
    ok &= text_says

    # shape 2: req_ids empty outright, reachable only via all_checks()
    mcpc = allc.get("discovery.mcp_transport_advertised")
    if mcpc is None:
        print("  ✗ blank_cite: discovery.mcp_transport_advertised not in all_checks()")
        return False
    empty_shape = list(merchant_checks._rids(mcpc, "2026-08-25")) == []
    print(f"  {'✓' if empty_shape else '✗'} blank_cite: discovery.mcp_transport_advertised "
          f"grades nothing at 2026-08-25 (req_ids={list(mcpc.req_ids)})")
    d2 = [(mcpc, {"status": "deviation", "kills": "1/1", "kill_safe": True,
                  "survivors": [], "observed": {"status": 200, "body": "{}"}})]
    x2 = _mrep.junit_xml(ctx, d2, meta)
    no_fail = "<failure" not in x2
    zero = 'failures="0"' in x2
    print(f"  {'✓' if no_fail else '✗'} blank_cite: no <failure> for it")
    print(f"  {'✓' if zero else '✗'} blank_cite: testsuite reports failures=\"0\" so the "
          f"count agrees with the elements")
    ok &= empty_shape and no_fail and zero

    # the text header must call an ungraded deviation an advisory
    buf2 = _io.StringIO()
    with _ctx.redirect_stdout(buf2):
        _mrep.render_deviations(ctx, d2, {"deviations": 0}, meta)
    hdr = next((l for l in buf2.getvalue().splitlines() if "DEVIATIONS" in l), "")
    adv = "1 advisory" in hdr and "exit code is unaffected" in hdr
    print(f"  {'✓' if adv else '✗'} blank_cite: text header names it an advisory "
          f"(got {hdr.strip()[:76]})")
    note = "no register row graded at 2026-08-25" in buf2.getvalue()
    print(f"  {'✓' if note else '✗'} blank_cite: the TEXT block carries the ungraded note, "
          f"so a reader of stdout is told as much as a reader of the JUnit")

    # Next steps must not contradict the block above it: rc is 0 here, but a check
    # DID deviate, so claiming "0 deviations for the checks run" is false.
    buf3 = _io.StringIO()
    with _ctx.redirect_stdout(buf3):
        _mrep.render_next_steps(ctx, d2, {"deviations": 0}, True)
    ns = buf3.getvalue()
    honest = "advisory deviation(s) above do not affect the exit code" in ns \
             and "0 deviations for the checks run" not in ns
    nm = next((l for l in x2.splitlines() if "<testcase" in l), "")
    tidy = 'name="discovery.mcp_transport_advertised"' in nm
    print(f"  {'✓' if tidy else '✗'} blank_cite: the JUnit entry is named by its check id "
          f"with no empty parens (got {nm.strip()[:70]})")
    ok2 = tidy
    print(f"  {'✓' if honest else '✗'} blank_cite: Next steps does not claim 0 deviations "
          f"on a run that reported an advisory one")
    return ok and adv and note and honest and ok2


def _advisory_not_must_failure_case():
    """A SHOULD or MAY deviation must not be published as a MUST failure.

    verdict_gate routes a non-mandatory deviation to advisories and the exit code
    stays 0, but junit_xml and the text header keyed on status alone, so the same
    result was written as <failure message="MUST violated: ..."> and printed under
    "a MUST was violated". The Action uploads that JUnit, so every consumer failed
    the job on something our own CLI calls advisory.
    """
    import re as _re, sys as _sys, pathlib as _pathlib
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    import merchant as _mrep

    prof = {"ucp": {"version": "2026-04-08",
                    "capabilities": {"dev.ucp.shopping.order": [
                        {"version": "2026-04-08", "spec": "s", "schema": "x"}]},
                    "services": {"dev.ucp.shopping": [
                        {"version": "2026-04-08", "transport": "rest",
                         "endpoint": "https://m.example/ucp"}]}}}
    ctx = _mrep.MerchantCtx("https://m.example", prof, {})
    chk = next((c for c in merchant_checks.all_checks()
                if c.keyword in ("SHOULD", "MAY")), None)
    if chk is None:
        print("  ✗ advisory: no SHOULD/MAY check found"); return False
    detail = [(chk, {"status": "deviation", "kills": "1/1", "kill_safe": True,
                     "survivors": [], "observed": {"status": 200, "body": "{}"}})]
    xml = _mrep.junit_xml(ctx, detail, {})
    # The property is that NO <failure> element is emitted at all, not merely that
    # the message avoids the word MUST: a <failure message="SHOULD violated"> still
    # fails every JUnit consumer while our own exit code stays 0. (A first version of
    # this case only matched the literal "MUST violated" and survived its own mutant.)
    msg = _re.search(r'<failure message="([^"]*)"', xml)
    ok = msg is None
    print(f"  {'✓' if ok else '✗'} advisory: a {chk.keyword} deviation ({chk.id}) emits "
          f"no <failure> element "
          f"(junit said {msg.group(1) if msg else 'no failure element'!r})")
    if ok:
        advisory = "advisory" in xml and chk.keyword in xml
        print(f"  {'✓' if advisory else '✗'} advisory: it is still reported, as a "
              f"{chk.keyword} advisory in system-out")
        ok &= advisory
    return ok


def _echo_not_graded_case():
    """The echo of a rejected discount code must stay UNGRADED, in both directions.

    Decision 49 and AMB-014 rule that no check may assert that `discounts.codes`
    echoes a rejected code, and none may assert that it does not: the sentence that
    states the echo is example narrative inside the Examples part of discount.md,
    `codes` is typed as the input field, and the owner sign-off of 2026-12-04 on the
    2026-11-18 basis batch says no test may assert it. Five predicates asserted it
    anyway and three MUST checks deviated on a conformant server.

    This case is the CONTROL for that fix, and it exists because the fix had none:
    every fixture in the tree echoes, so putting the assertion back left the whole
    gate table green. Each predicate that reads a discount response is fed the two
    conformant shapes (accepted codes only, and no `codes` member at all) and must
    be CLEAN, and then the shapes that ARE graded, which must still deviate, so the
    case cannot pass by a predicate going vacuous.
    """
    import json as _json, sys as _sys, pathlib as _pathlib
    from types import SimpleNamespace
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1] / "checks"))
    import engine as _e
    import area_discount as _ad
    import merchant_checks_01_11_01_23 as _m01
    import merchant_checks_04_08 as _m48
    import golden_check_08_25 as _g

    CLEAN, DEV = _e.CLEAN, _e.DEVIATION
    ctx = SimpleNamespace(config={"discount": {"valid_code": "10OFF",
                                               "invalid_code": "INVALID_CODE",
                                               "second_valid_code": "TEA5"}})
    def R(body, status=200):
        return _e.Resp(status, {"Content-Type": "application/json"},
                       _json.dumps(body).encode())
    base = {"id": "chk_1", "status": "incomplete",
            "totals": [{"type": "subtotal", "amount": 1000}, {"type": "total", "amount": 1000}]}
    def b(**kw):
        return {**base, **kw}
    msg = [{"type": "warning", "code": "discount_code_rejected",
            "content": "Discount code 'INVALID_CODE' could not be applied."}]
    A = {"code": "10OFF", "amount": 100}

    # (predicate, label, body, want) — `want` is the verdict the ruling requires
    cases = [
        # --- the two conformant shapes: no echo, and no `codes` member at all ---
        (lambda r: merchant_checks.p_disc_reject_one(r, ctx), "p_disc_reject_one accepted-codes-only",
         b(discounts={"codes": ["10OFF"], "applied": [A]}), CLEAN),
        (lambda r: merchant_checks.p_disc_reject_one(r, ctx), "p_disc_reject_one no codes member",
         b(discounts={"applied": [A]}), CLEAN),
        (lambda r: merchant_checks.p_disc_rejected_msg(r, ctx), "p_disc_rejected_msg no codes member",
         b(discounts={"applied": [A]}, messages=msg), CLEAN),
        (lambda r: merchant_checks.p_disc_rejected_msg(r, ctx), "p_disc_rejected_msg no discounts member",
         b(messages=msg), CLEAN),
        (lambda r: merchant_checks.p_disc_unknown(r, ctx), "p_disc_unknown no discounts member",
         b(), CLEAN),
        (lambda r: merchant_checks.p_disc_unknown(r, ctx), "p_disc_unknown empty applied, no codes",
         b(discounts={"applied": []}), CLEAN),
        (_ad.chk_reject_one, "chk_reject_one accepted-codes-only",
         b(discounts={"codes": ["10OFF"], "applied": [A]}), CLEAN),
        (_ad.chk_unknown_ignored, "chk_unknown_ignored no discounts member", b(), CLEAN),
        (lambda r: _m01.p_codes_replaced(r, ctx), "p_codes_replaced no codes member",
         b(discounts={"applied": [{"code": "TEA5", "amount": 50}]}), CLEAN),
        (lambda r: _m48.p_replacement(r, ctx), "p_replacement no codes member",
         b(discounts={"applied": [{"code": "TEA5", "amount": 50}]}), CLEAN),
        # --- the shapes that ARE graded: the case must not pass on vacuous predicates ---
        (lambda r: merchant_checks.p_disc_reject_one(r, ctx), "p_disc_reject_one rejected code APPLIED",
         b(discounts={"applied": [A, {"code": "INVALID_CODE"}]}), DEV),
        (lambda r: merchant_checks.p_disc_rejected_msg(r, ctx), "p_disc_rejected_msg no message at all",
         b(discounts={"applied": [A]}), DEV),
        (lambda r: merchant_checks.p_disc_rejected_msg(r, ctx), "p_disc_rejected_msg discounts mistyped",
         b(discounts=[{"code": "INVALID_CODE"}], messages=msg), DEV),
        (lambda r: merchant_checks.p_disc_unknown(r, ctx), "p_disc_unknown bogus code applied",
         b(discounts={"applied": [{"code": "INVALID_CODE", "amount": 100}]}), DEV),
        (lambda r: merchant_checks.p_disc_unknown(r, ctx), "p_disc_unknown discount total present",
         b(discounts={"applied": []}, totals=[{"type": "discount", "amount": -100}]), DEV),
        (lambda r: merchant_checks.p_disc_unknown(r, ctx), "p_disc_unknown discounts mistyped",
         b(discounts=[{"code": "INVALID_CODE", "amount": 100}]), DEV),
        (_ad.chk_unknown_ignored, "chk_unknown_ignored discounts mistyped",
         b(discounts=[{"code": "TOTALLY_BOGUS", "amount": 100}]), DEV),
        (lambda r: _m01.p_codes_replaced(r, ctx), "p_codes_replaced replaced code still applied",
         b(discounts={"applied": [{"code": "10OFF"}, {"code": "TEA5"}]}), DEV),
        (lambda r: _m48.p_replacement(r, ctx), "p_replacement replaced code still in codes",
         b(discounts={"codes": ["10OFF", "TEA5"], "applied": [{"code": "TEA5"}]}), DEV),
        (lambda r: _m48.p_replacement(r, ctx), "p_replacement codes holding a non-string (no raise)",
         b(discounts={"codes": [{"nested": 1}], "applied": [{"code": "TEA5"}]}), CLEAN),
    ]
    ok = True
    for fn, label, body, want in cases:
        try:
            got = fn(R(body))
        except Exception as exc:                                  # noqa: BLE001
            got = f"RAISED {type(exc).__name__}: {exc}"
        good = got == want
        ok &= good
        if not good:
            print(f"  ✗ echo-not-graded: {label} -> {got!r}, want {want!r}")
    # the golden-0825 row predicate took the same assertion and is fixed with them
    gstat, gbody = 201, {"discounts": {"applied": []},
                         "messages": [{"type": "warning", "code": "discount_code_rejected",
                                       "content": "Discount code 'INVALID_CODE' could not be applied.",
                                       "path": "$.discounts.applied"}]}
    gok, gdetail = _g.p_rejected_code_surfaced(gstat, gbody)
    if not gok:
        print(f"  ✗ echo-not-graded: golden p_rejected_code_surfaced on a no-codes body -> {gdetail}")
    silent = _g.p_rejected_code_surfaced(201, {"discounts": {"applied": []}})[0]
    if silent:
        print("  ✗ echo-not-graded: golden p_rejected_code_surfaced passes a SILENT rejection")
    ok &= gok and not silent
    print(f"  {'✓' if ok else '✗'} echo-not-graded: {len(cases) + 2} predicate verdicts pinned "
          f"(the echo ungraded both ways, the graded clauses still deviating)")
    return bool(ok)


def selftest():
    """Hermetic structural cases (no server). D2-02 `unique_check_ids`: every MCheck
    id across the whole merchant check set must be unique — the reach report
    (coverage/reach_report.json) keys corroboration by `version:module:check_id`,
    and validate_probe_hygiene / known_reference_defects key by check id, so two
    checks sharing an id silently share (and can mis-attribute) each other's
    evidence and defect acknowledgements."""
    from collections import Counter
    ids = [c.id for c in merchant_checks.all_checks()]
    dupes = sorted(i for i, n in Counter(ids).items() if n > 1)
    ok = len(ids) == len(set(ids))
    print(f"  {'✓' if ok else '✗'} unique_check_ids: {len(ids)} MCheck ids, "
          f"{len(set(ids))} distinct"
          + ("" if ok else f"  <-- duplicated: {dupes}"))

    # B3 (owner ruling 2026-09-10; W0-review ruling (a)): OVR-002 — "The `spec` and `schema`
    # fields are REQUIRED for all capabilities" (overview.md#L82, the REQUIRED half of the
    # sentence whose MUST half is OVR-003) — is graded by the 04-08 envelope profile check
    # that already reads those URLs, profile.spec_url_authority. Attribution alone would be
    # vacuous: the check must also KILL a capability entry that lacks either field.
    # Hermetic: a conformant synthetic profile as the golden Resp, engine.mutate for the
    # defects, the check's own predicate + declared mutation list.
    ok &= _ovr002_case()
    # normative-basis-adjudication-2026-12-07 FLAG CHECK on DSC-004: p_disc_cleared
    # redded a conformant Business carrying an automatic discount, and contradicted
    # DSC-013's p_automatic_survives on the same probe. Hermetic predicate cases.
    # normative-basis-adjudication-2026-12-07 FLAG CHECK on CHK-021: the binding id
    # inherited CHK-025's deviation on a response the spec MANDATES. Per-id verdicts.
    ok &= _call_pred_fallback_case()
    ok &= _chk021_binding_case()
    ok &= _dsc004_automatic_case()
    ok &= _expected_skips_cases()
    ok &= _kill_safe_report_case()
    ok &= _graded_ids_in_report_case()
    ok &= _ungraded_deviation_case()
    ok &= _blank_citation_case()
    ok &= _advisory_not_must_failure_case()
    ok &= _echo_not_graded_case()
    print(f"\nvalidate_merchant_checks selftest: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def build_parser():
    ap = argparse.ArgumentParser(description="Reference gate for merchant checks.")
    ap.add_argument("--server", default="http://localhost:8182")
    ap.add_argument("--golden", choices=sorted(GOLDENS), default="flower",
                    help="which golden's config to use (flower=Flower Shop, controlled=our fixture)")
    ap.add_argument("--selftest", action="store_true",
                    help="hermetic structural cases only (unique_check_ids); no server")
    ap.add_argument("--record", metavar="FILE",
                    help="write a run record {golden, served_version, ran, skipped:{id: class}} for "
                         "validate_dormancy.py (D1-07)")
    ap.add_argument("--expected-skips", metavar="FILE",
                    help="the pinned skip population for this golden (D1-10): any skip outside it, "
                         "a pinned id that ran, a class change, an expired review_by or a spec_pin "
                         "drift fails the gate")
    ap.add_argument("--write-expected-skips", metavar="FILE",
                    help="DELIBERATE regeneration: write this run's skip population as the pinned "
                         "file (review_by = today + 30 d, moving tier) — review the diff")
    ap.add_argument("--today", help="ISO date override for the review_by clock (tests)")
    return ap


def main():
    args = build_parser().parse_args()
    if args.selftest:
        return selftest()
    profile, _ = discover(args.server)
    ctx = MerchantCtx(args.server, profile, GOLDENS[args.golden])
    results, detail = merchant_checks.run_merchant_checks(ctx)

    from validate_probe_hygiene import load_known
    known_defects = load_known() if args.golden == "flower" else {}
    broken, weak, ok, skipped, ref_defects = [], [], [], [], []
    for chk, d in detail:
        st = d["status"]
        # any not-applicable/not-tested status (incl. suffixed reasons like
        # "not-applicable (no MCP transport)") is a legitimate skip on a golden
        # that lacks the capability/transport — not a broken check
        if isinstance(st, str) and st.startswith(("not-applicable", "not-tested")):
            skipped.append((chk.id, st)); continue
        if st != CLEAN:                       # deviation/inconclusive on a KNOWN-GOOD server → broken check
            # ...unless the golden is known NOT to be good on this exact point. This gate
            # rests on the golden being conformant; where we have diagnosed, fixed and
            # reported a defect in it, the deviation is a true finding about the reference
            # and not evidence that our check is broken. The register demands an upstream
            # link and self-expires once the defect stops reproducing (probe-hygiene), so
            # this cannot become a way to keep a genuinely broken check green.
            if chk.id in known_defects:
                ref_defects.append((chk.id, st, known_defects[chk.id])); continue
            broken.append((chk.id, st)); continue
        if not d.get("kill_safe"):            # clean but mutations survive → can false-PASS
            weak.append((chk.id, d.get("survivors"))); continue
        ok.append(chk.id)

    print(f"Reference gate — merchant checks vs {args.server}\n")
    for cid in ok:
        print(f"  ✓ {cid:32} sound (clean-pass + kill_safe)")
    for cid, st in skipped:
        print(f"  · {cid:32} skipped on reference ({st})")
    for cid, st in broken:
        print(f"  ✗ {cid:32} BROKEN — {st} on known-good server (false-deviation generator)")
    for cid, surv in weak:
        print(f"  ✗ {cid:32} WEAK — not kill_safe, survivors={surv} (can false-PASS)")
    for cid, st, d in ref_defects:
        print(f"  ! {cid:32} {st} caused by a REPORTED defect in the golden, not by the check")
        print(f"      {d['upstream']} (filed {d['filed']})")

    if args.record:
        per_id = {chk.id: d["per_id"] for chk, d in detail if "per_id" in d}
        _write_record(args.record, args.golden, args.server, ctx, ok, broken, weak, ref_defects, skipped,
                      per_id=per_id)
    n_run = len(ok) + len(broken) + len(weak)
    skipped_classes = {cid: skip_class(st) for cid, st in skipped}
    ran_ids = sorted(set(ok) | {c for c, _ in broken} | {c for c, _ in weak} | {c for c, _, _ in ref_defects})
    from datetime import date, timedelta
    today = date.fromisoformat(args.today) if args.today else date.today()
    if args.write_expected_skips:
        doc = generate_expected_skips(args.golden, ctx.version, skipped_classes,
                                      (today + timedelta(days=30)).isoformat(), lock_pins())
        pathlib.Path(args.write_expected_skips).write_text(json.dumps(doc, indent=1) + "\n")
        print(f"\n  wrote {args.write_expected_skips}: {len(doc['expected_skips'])} pinned skips "
              f"(review_by {doc['review_by']}) — review the diff before committing")
    if args.expected_skips:
        expected = load_expected_skips(args.expected_skips)
        src, lines, n_pinned, n_unexpl = evaluate_expected_skips(
            expected, skipped_classes, ran_ids, golden=args.golden, served_version=ctx.version,
            today=today, pins=lock_pins())
        for l in lines:
            print(f"  ✗ {l}")
        verdict = "GATE FAILED" if (broken or weak or src) else "GATE PASSED"
        print(f"\n  {len(ok)}/{n_run} run checks sound · {n_pinned} skipped (pinned) · "
              f"{n_unexpl} unexplained · {verdict}")
        return 1 if verdict == "GATE FAILED" else 0
    print(f"\n  {len(ok)}/{n_run} run checks sound · {len(skipped)} skipped (n/a on reference)")
    if broken or weak:
        print("  GATE FAILED — fix the check(s) above before they can grade a real merchant.")
        return 1
    print("  GATE PASSED — every runnable merchant check is sound on the reference server.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
