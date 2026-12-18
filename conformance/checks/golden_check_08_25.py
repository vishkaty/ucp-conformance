#!/usr/bin/env python3
"""
golden_check_08_25.py — P3 wave 2: 2026-08-25 register rows that can ONLY be graded
against a LIVE golden-0825 server (signatures/keys, payment-credential shapes,
fulfillment open-vocabulary + destinations, buyer-consent Purpose/Segment shape) —
unblocked by the R11 defect-injection battery landing (server/defects_config.json,
conformance/selfcheck/validate_golden_0825_battery.py).

This is a SIBLING of struct_check_08_25.py, not an extension of it: struct_check
covers rows checkable WITHOUT the golden and WITHOUT the schema-oracle CLI (pure
algorithms); this file covers rows whose only honest evidence is the golden's
actual served wire behavior, corroborated by the same official ucp-schema oracle
the R11 battery uses wherever the schema itself enforces the rule.

EVIDENCE CLASS (PLAN-0825 §B/§E; no 08-25 check may claim live-wire — the golden
is OUR OWN adaptation, not an independently-authored server, so the honest ceiling
is fixture-schema, and anything the oracle cannot see is self-referenced):

  * fixture-schema — the check's CLEAN/DEVIATION verdict is the official ucp-schema
    oracle's own verdict on the golden's real wire response (schema_oracle.py,
    same binary + pin the R11 battery and every other selfcheck gate use). SIG-007,
    FUL-003, FUL-007, FUL-008, FUL-030, CNST-001, CNST-003.
  * self-referenced — the violated rule is NOT a JSON-Schema constraint the
    released corpus can express (the schema permits the shape either way; the MUST
    is conditional/behavioral prose), so THIS check's own predicate is the only
    judge. Both cases here were empirically verified against the pinned oracle
    before being classed this way (not assumed): SIG-008 (profile.json's `keys` is
    OPTIONAL, so an empty/absent keys[] is schema-valid even though the prose MUST
    requires it once a profile actually publishes a key — see R14/R8 in
    ops/GAP-LEDGER-0825.md) and PAY-011/PAY-012 (injecting a leaked credential.token
    into a real, otherwise-valid complete_checkout response still validates clean —
    `ucp_response: omit` is a codegen/docs directive, not a keyword that becomes
    `additionalProperties: false` anywhere in this corpus).

KILL-PROOF: every row below arms a NAMED mutant from
server/defects_config.json (either the shared "mutants" array, oracle-graded and
also exercised by the standing R11 report gate, or the new "self_referenced_mutants"
array, graded only here — see that file's own $comment) against a SINGLE hot-reloaded
golden-0825 instance (own port, 8198 — battery owns 8199, selftest.sh's main golden
owns 8182; never touches either), proving CLEAN -> arm -> DEVIATION -> disarm ->
CLEAN again (RESTORED) per row, exactly the R11 battery's FIRED/CAUGHT/RESTORED
discipline, just judged by this file's predicates instead of validate_golden_0825_
battery.py's generic run_oracle() dispatch.

Rows converted (register: conformance/requirements/2026-08-25/):
  ERR-028/029/030 (x2) Error envelope on an unknown route (404 not_found)  (fixture-schema; D3-04)
           and on an un-representable request (422 invalid_request, R15)
  FUL-030  (omit-type) destinations[].type defaulted when the platform       (self-referenced; D3-04)
           omits it (C3b)
  DSC-007  Rejected codes communicated via messages[]                        (self-referenced; D3-04)
  DSC-030  Accept-one-reject-one                                              (self-referenced; D3-04)
  OVR-069  Leaf profile's ucp.version equals its                (self-referenced; D3-03)
           supported_versions key
  OVR-009  Leaf profile MUST NOT contain supported_versions     (self-referenced; D3-03)
  SIG-007  Public keys MUST be RFC 7517 JWK              (fixture-schema)
  SIG-008  Public keys published at the canonical         (self-referenced)
           top-level keys[] location
  PAY-011  Credentials MUST NOT be echoed in responses     (self-referenced)
  PAY-012  Token credential value is omit-on-response      (self-referenced)
  FUL-003  fulfillment_method MUST include id/type/        (fixture-schema)
           line_item_ids (open vocabulary on `type` —
           positively demonstrated, not just un-asserted)
  FUL-007  fulfillment_group MUST include id/              (fixture-schema)
           line_item_ids
  FUL-008  fulfillment_option MUST include id/title/       (fixture-schema)
           totals
  FUL-030  shipping_destination MUST include id and a      (fixture-schema)
           const "shipping_address" type discriminator
  CNST-001 consent_purpose MUST include granted/source/    (fixture-schema)
           description (an OBJECT, never a bare boolean)
  CNST-003 consent_purpose.source MUST be exactly          (fixture-schema)
           "business" or "platform"

P3 wave 3 additions (2026-09-01, lane/p3-wave3) — checkout-lifecycle, cart, order
golden-wire rows, all fixture-schema, all judged by _oracle_root against the base
cart/checkout/order schema (no extension involved, unlike FUL-*/CNST-* above):
  CHK-033     Checkout status enum constrained to the six lifecycle values
  CHK-034     Checkout response MUST include required top-level fields --
              proven across create/read/update/cancel (4 sibling Row entries,
              1 register row; no dedicated "required fields" mutant exists for
              the complete op, so that op is not one of the 4)
  CART-029    Cart response MUST include required top-level fields -- proven
              across create/read/update/cancel (4 sibling Row entries)
  CART-031    Cart line item MUST include id/item/quantity/totals
  CART-032    Cart line item quantity MUST be an integer >= 1
  CART-033    Cart line item's item MUST include id/title/price
  ORD-003     order.currency is REQUIRED
  ORD-004     order.line_items is REQUIRED
  ORD-005     Each order line item requires id/item/quantity/totals/status
  ORD-006     Order line item quantity requires total/fulfilled
  ORD-018     Each fulfillment expectation requires id/line_items/
              method_type/destination
  ORD-019     Each fulfillment event requires id/occurred_at/type/line_items
              (fixture calls POST /testing/simulate-shipping/{id} first so
              fulfillment.events[] is non-empty -- a bare create->complete
              order never populates one)
  ORD-020     Order confirmation (checkout.order) requires id and
              permalink_url -- graded on POST /checkout-sessions/{id}/complete,
              NOT on GET /orders/{id} (see the row's own comment: the cited type
              order_confirmation.json is $ref'd only from checkout.json:138;
              corrected 2026-09-22 with the mutant order-confirmation-drop-
              permalink, which this row alone claims)

10 new mutants added to defects_config.json's "mutants" array
(cart-line-item-drop-quantity, cart-quantity-below-minimum, cart-item-drop-price,
order-drop-currency, order-drop-line-items, order-line-item-drop-status,
order-quantity-drop-fulfilled, order-expectation-drop-method-type,
order-event-drop-occurred-at, and order-confirmation-drop-permalink added
2026-09-22 for ORD-020); the other 5 rows above (CHK-033/034 x4, CART-029 x4,
ORD-003/004) reuse the 21 mutants already in the battery catalog from
R11/wave 2, previously exercised only by the report-only battery gate and now
also load-bearing for a register row here. order-drop-permalink (GET
/orders/{id}, order.json's own root required[]) stays in that catalog as
battery-only evidence: no 08-25 register row claims order.permalink_url on the
order entity -- ORD-003 (currency) and ORD-004 (line_items) are the only rows
quoting order.json#L25 -- and deleting a firing, caught mutant to tidy the
bookkeeping would be removing coverage, which docs/TEST-INTEGRITY.md forbids.

Rows explicitly LEFT BLOCKED this wave (one-line reasons; never a vacuous check —
see the module-level BLOCKED list at the bottom and the lane report for the
full evidence trail):
  SIG-044..049 (WBA-shape), SIG-050 (EdDSA signature encoding),
  PAY-020/021/022/024 + pan_credential/network_token_credential successors,
  ORD-008/ORD-034 (adjustments -- this golden never produces one organically).

P3 wave 4 additions (2026-09-01, lane/p3-wave4) — discount (checkout_service.py's
real discount-code engine: batch lookup by code, case-insensitive match, positive
applied[].amount / negative totals[] amount, replace-not-accumulate on every
recalculation) and totals (the same checkout wire responses' totals[] array),
all fixture-schema, all judged by _oracle_against/_oracle_root:
  DSC-020     discounts.applied[].amount MUST be a positive integer
  DSC-023     applied_discount MUST include title and amount
  DSC-026     allocation MUST include path and amount
  TOT-005     Exactly one totals entry of type "subtotal" MUST be present
  TOT-006     Exactly one totals entry of type "total" MUST be present
  TOT-014,    Subtractive well-known totals types (discount, items_discount)
  DSC-021     MUST have negative amounts (one register requirement, two ids —
              discount.md's own DSC-021 states checkout/index.md's TOT-014
              rule for the discount type specifically -- same rule, different
              words, not a verbatim restatement; same schema
              constraint, same mutant, same check — the CHK-034-style
              multi-id-one-Row precedent this file already uses)
  TOT-015     Additive well-known totals types (subtotal, fulfillment, tax,
              fee) MUST have non-negative amounts
  TOT-020     Each top-level totals entry requires both type and amount

7 new mutants added to defects_config.json's "mutants" array this wave
(discount-applied-drop-title, discount-allocation-drop-path,
totals-discount-amount-not-negative, totals-fulfillment-amount-negative,
totals-missing-subtotal, totals-missing-total, totals-entry-drop-type);
DSC-020 reuses the "discount-negative-amount" mutant that has sat in the
battery catalog since R11/wave 2 without a load-bearing check until now.

Rows explicitly LEFT BLOCKED this wave (see the module-level BLOCKED list):
  DSC-003/004/005/007 (discount-code replacement/clear/case-match/rejection-
  messaging semantics -- multi-request behavioral proofs, not a single mutant
  arm/disarm; deferred, not attempted, to keep this wave's checks to the
  proven single-mutant idiom), DSC-006/DSC-008/DSC-012/DSC-029
  (this golden never applies an AUTOMATIC discount -- no "automatic:true"
  code path exists in services/checkout_service.py; rejected-code messaging
  and accept-one-reject-one, DSC-007/DSC-030, ARE converted since D3-04), DSC-018/DSC-019
  (items_discount classification -- the golden's one allocation always points
  at $.totals[?(@.type=='subtotal')], never at a line item, so it never
  produces an items_discount total; same "not organically produced" doctrine
  as ORD-008/034), DSC-022 (allocations-sum-to-amount invariant -- trivially
  true by construction, only ever one allocation, not a meaningful kill-test),
  DSC-024/DSC-025 (applied_discount.method/priority -- never set by
  AppliedDiscount(...) in checkout_service.py, so no wire response ever
  carries either field to mutate), DSC-027/DSC-028 (discounts.applied /
  discounts on complete are ucp_request:"omit" -- REQUEST-side obligations;
  defects.py mutates only served RESPONSE bodies, the same PAY-020/021/024
  no-natural-fit reason already recorded above), TOT-004 (unknown totals
  types require display_text -- this golden only ever emits the well-known
  subtotal/fulfillment/discount/total types, never a custom one), TOT-017/
  TOT-019 (totals[].lines[] sub-line invariant/shape -- this golden never
  populates a `lines[]` sub-breakdown on any totals entry), TOT-021 (price.json
  amount+currency -- grepped clean across the whole 08-25 corpus:
  price.json is referenced ONLY by price_range.json, a catalog-only type;
  this golden implements no catalog capability at all, so no wire response
  ever carries a price.json-shaped object -- checkout/cart/order line items
  carry a bare amount.json integer instead).

Wiring: run_suite.py gate "golden-check-08-25" (hermetic — boots its own
golden-0825, own port, no dependency on an already-running --server or on 8182).
ATTRIBUTED into matrix.py / coverage export as of the 2026-08-31 conversion-phase
flip (CHECKS below, mirroring struct_check_08_25.py's own precedent — VERSIONS
marker scopes both files to 2026-08-25 only). Deliberately NOT wired into
checkset_manifest.py (that manifest governs the LIVE 01/04-08 checksets run_suite.py
gates release on; this file's own gate is separate and hermetic, per above).

EVIDENCE CLASSIFICATION is MECHANICAL, never the `evidence` field above (that field
is documentation for the human reading this file, matching the table in this
docstring — coverage/evidence.py never reads it): each Row exposes `predicate`
(NOT `fetch_fn`), so evidence.acquisition() sees no wire-reaching fetch and
classifies 'fixture' — correct in spirit, since a golden-0825 instance is a local,
ephemerally-booted synthetic target, never an independently-authored server (it can
never appear in ci/differential_targets.json, so it must never be reachable via the
'wire' acquisition path, which exists ONLY to test for INDEPENDENT-target reach and
would otherwise force every row here into the live-wire/self-referenced binary,
losing the fixture-schema distinction entirely). From there, coverage/evidence.py's
existing _fixture_oracle() mechanism (unchanged) walks each row's `predicate`
closure: SIG-007/FUL-003/FUL-007/FUL-008/FUL-030/CNST-001/CNST-003 transitively
reference the `so` (schema_oracle) module global -> fixture-schema; SIG-008/
PAY-011/PAY-012 reference only this file's own p_keys_published/p_no_credential_leak
predicates, no oracle reach -> self-referenced. This MUST equal the table above —
if it ever doesn't, the classifier is not deriving what the file's own docstring
claims, which is exactly the hand-label-vs-mechanics gap validate_evidence_class.py
exists to catch.

Run:  python3 conformance/checks/golden_check_08_25.py
Exit 0 = every row clean-pass + kill-safe; 1 = a row failed or a mutant survived;
2 = the golden could not boot / the oracle binary or vendor tree is unavailable
(honest skip, mirrors every other oracle-backed gate in this suite).
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
from collections import namedtuple

ROOT = pathlib.Path(__file__).resolve().parents[2]
SELF = ROOT / "conformance" / "selfcheck"
GOLDEN_DIR = ROOT / "conformance" / "testbed" / "golden-0825"
SERVER_DIR = GOLDEN_DIR / "server"
DEFECTS_CONFIG = SERVER_DIR / "defects_config.json"

sys.path.insert(0, str(SELF))
import schema_oracle as so  # noqa: E402

sys.path.insert(0, str(SERVER_DIR))
import defects  # noqa: E402  (arm/disarm via defects.write_state — same primitive
                              # validate_golden_0825_battery.py uses, not reimplemented)

VERSION = "2026-08-25"
VERSIONS = ("2026-08-25",)  # matrix.py / verify_citations.py scope marker — see
                            # struct_check_08_25.py's own docstring for why this
                            # matters (a filename-only version-token fallback would
                            # otherwise default this file to ALL four pinned versions)

PORT = int(os.environ.get("GOLDEN_CHECK_08_25_PORT", "8198"))
BASE = f"http://localhost:{PORT}"
SIM_SECRET = "golden-check-08-25-secret"


class OracleUnavailable(RuntimeError):
    pass


def _require_oracle():
    base = so.SCHEMA_BASE.get(VERSION)
    if base is None or not base.exists():
        raise OracleUnavailable(f"conformance/.vendor/ucp-{VERSION} not fetched")
    if not so.bin_for(VERSION).exists():
        raise OracleUnavailable(f"ucp-schema validator not built at {so.bin_for(VERSION)}")
    # D4-04 boot guard: the per-version build must be the manifest's (commit + --version
    # fingerprint); a mismatch is an honest SKIP ("oracle SHA mismatch"), never a verdict.
    import validate_schema_oracle_manifest as vsom
    rc, line = vsom.boot_guard(VERSION)
    if rc != 0:
        raise OracleUnavailable(line)


# ---------------------------------------------------------------------------
# server lifecycle (mirrors validate_golden_0825_battery.py's Golden class)
# ---------------------------------------------------------------------------


class Golden:
    def __init__(self, db_dir, defects_config, state_file):
        self.db_dir = pathlib.Path(db_dir)
        self.defects_config = defects_config
        self.state_file = state_file

    def start(self):
        env = dict(os.environ)
        env["PORT"] = str(PORT)
        env["DB_DIR"] = str(self.db_dir)
        env["SIM_SECRET"] = SIM_SECRET
        env["DEFECTS_CONFIG"] = str(self.defects_config)
        env["DEFECTS_STATE_FILE"] = str(self.state_file)
        serve = GOLDEN_DIR / "serve_golden_0825.sh"
        result = subprocess.run([str(serve)], env=env, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(
                f"serve_golden_0825.sh failed (exit {result.returncode}):\n"
                f"stdout={result.stdout}\nstderr={result.stderr}"
            )

    def stop(self):
        env = dict(os.environ)
        env["PORT"] = str(PORT)
        env["DB_DIR"] = str(self.db_dir)
        stop = GOLDEN_DIR / "stop_golden_0825.sh"
        subprocess.run([str(stop)], env=env, capture_output=True, text=True, timeout=60)


def arm(state_file, name):
    defects.write_state(str(state_file), name)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def ucp_headers():
    suffix = uuid.uuid4().hex[:8]
    return {
        "Content-Type": "application/json",
        "Idempotency-Key": f"idem-{suffix}",
        "Request-Id": f"req-{suffix}",
        "Request-Signature": f"sig-{suffix}",
        "UCP-Agent": 'profile="http://localhost:9/.well-known/ucp"; version="2026-08-25"',
        "Simulation-Secret": SIM_SECRET,
    }


def http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=ucp_headers())
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


def _fulfillment_block():
    """A shipping method whose group selects a REAL shipping-rate option
    (std-ship, from test_data/flower_shop/shipping_rates.csv) — this is what
    makes groups[0].options[] genuinely populated in the response (verified
    empirically, not assumed), which FUL-008's check needs."""
    return {
        "methods": [
            {
                "id": "method_1", "type": "shipping", "line_item_ids": [],
                "destinations": [{"id": "dest_1", "type": "shipping_address", "address_country": "US"}],
                "selected_destination_id": "dest_1",
                "groups": [{"id": "group_1", "line_item_ids": [], "selected_option_id": "std-ship"}],
            }
        ]
    }


def _create_checkout(extra_fields=None):
    body = {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": _fulfillment_block(),
    }
    if extra_fields:
        body.update(extra_fields)
    return http("POST", "/checkout-sessions", body)


def _create_checkout_open_vocab_fulfillment_type():
    """FUL-003's positive open-vocabulary proof: a fulfillment_method.type value
    OUTSIDE the retired 01-23-era closed {shipping, pickup} enum (fulfillment_
    method.json's `type` carries no `enum` at 08-25 — verified at the artifact,
    conformance/.vendor/ucp-2026-08-25 — only a description noting `shipping`/
    `pickup` as well-known and "Businesses MAY use additional values"). No
    destinations/groups needed for a non-shipping type."""
    body = {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": {"methods": [{"id": "method_open", "type": "digital_download",
                                      "line_item_ids": ["placeholder"]}]},
    }
    return http("POST", "/checkout-sessions", body)


def _create_checkout_with_consent(purpose_fields):
    """A checkout whose buyer.consent carries ONE purpose
    (com.example.marketing — the same key the pre-existing consent-invalid-
    source mutant uses, so the shared route's clean/armed cases line up).

    NOTE (recorded honestly, not worked around silently): this golden's
    request-side model currently requires `description` on a submitted
    consent purpose even though buyer_consent.json marks it
    `"ucp_request": "omit"` (the platform should not need to send it) —
    confirmed live 2026-08-31 (lane/p3-wave2): omitting it crashes
    create_checkout with an unhandled pydantic ValidationError -> bare 500,
    the same exception-handling gap class STATUS.md already documents for
    buyer_consent (R10a) and explicitly rules out of scope for a schema-
    migration pass. Sending `description` anyway is a valid input (the spec
    never forbids it) and is NOT what this check grades, so it works around
    the gap rather than silently depending on it; see the module docstring's
    BLOCKED-rows section — this specific finding is recorded in
    GAP-LEDGER-0825.md, not fixed here.
    """
    body = {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": _fulfillment_block(),
        "buyer": {"consent": {"com.example.marketing": purpose_fields}},
    }
    return http("POST", "/checkout-sessions", body)


def _create_checkout_with_consent_key(key):
    """A checkout whose buyer.consent carries one purpose under an arbitrary
    KEY (D3-04's ERR-028.validation-422 row sends a non-reverse-DNS key)."""
    body = {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": _fulfillment_block(),
        "buyer": {"consent": {key: {"granted": True, "source": "platform", "description": "x"}}},
    }
    return http("POST", "/checkout-sessions", body)


def _create_checkout_with_discount(codes):
    """DSC-020/DSC-023/DSC-026/TOT-014's fixture: a checkout with a real
    fulfillment method AND one matching discount code (10OFF -- 10% off,
    test_data/flower_shop/discounts.csv), so checkout_service.py's discount
    engine actually populates discounts.applied[0] and a totals[] entry of
    type "discount". The totals-discount-amount-not-negative mutant replaces the WHOLE `totals` array rather than setting an index, so it does not depend on this ordering."""
    body = {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": _fulfillment_block(),
        "discounts": {"codes": codes},
    }
    return http("POST", "/checkout-sessions", body)


def _checkout_read_response():
    """CHK-034's read sub-check: a fresh checkout's GET response (create itself
    is never mutated here -- checkout-read-drop-totals only matches GET)."""
    st, checkout = _create_checkout()
    if st != 201 or not isinstance(checkout, dict):
        return 0, None
    return http("GET", f"/checkout-sessions/{checkout['id']}")


def _checkout_update_response():
    """CHK-034's update sub-check: PUT full-replacement per CART-017/CHK-020's
    own MUST (the same line_items + fulfillment shape create used, matching
    checkout-update-drop-line-items' target field)."""
    st, checkout = _create_checkout()
    if st != 201 or not isinstance(checkout, dict):
        return 0, None
    return http("PUT", f"/checkout-sessions/{checkout['id']}", {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": _fulfillment_block(),
    })


def _checkout_cancel_response():
    st, checkout = _create_checkout()
    if st != 201 or not isinstance(checkout, dict):
        return 0, None
    return http("POST", f"/checkout-sessions/{checkout['id']}/cancel")


def _create_cart():
    body = {"line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}]}
    return http("POST", "/carts", body)


def _cart_read_response():
    st, cart = _create_cart()
    if st != 201 or not isinstance(cart, dict):
        return 0, None
    return http("GET", f"/carts/{cart['id']}")


def _cart_update_response():
    st, cart = _create_cart()
    if st != 201 or not isinstance(cart, dict):
        return 0, None
    return http("PUT", f"/carts/{cart['id']}", {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 2}],
    })


def _cart_cancel_response():
    st, cart = _create_cart()
    if st != 201 or not isinstance(cart, dict):
        return 0, None
    return http("POST", f"/carts/{cart['id']}/cancel")


def _order_response():
    """ORD-*'s base fixture: a full create -> complete round trip, then GET the
    resulting order. Returns (status, body); (0, None) if any leg of the setup
    itself fails (an ERROR, not a row verdict, mirroring _complete_checkout's
    own convention)."""
    completed = _complete_checkout()
    if completed is None:
        return 0, None
    order_id = (completed.get("order") or {}).get("id")
    if not order_id:
        return 0, None
    return http("GET", f"/orders/{order_id}")


def _order_response_after_shipping():
    """ORD-019's fixture: same as _order_response, plus one POST
    /testing/simulate-shipping/{id} call first so fulfillment.events[] is
    non-empty (services/checkout_service.py's ship_order -- the only path in
    this golden that ever populates an event). This test-only route is
    Simulation-Secret-gated like /testing/simulate-shipping already is
    elsewhere in this file, and its own route never matches an armed order-*
    mutant (all of them target GET /orders/{id}), so calling it mid-sequence
    is safe under every arm state."""
    completed = _complete_checkout()
    if completed is None:
        return 0, None
    order_id = (completed.get("order") or {}).get("id")
    if not order_id:
        return 0, None
    st_ship, _ = http("POST", f"/testing/simulate-shipping/{order_id}")
    if st_ship != 200:
        return 0, None
    return http("GET", f"/orders/{order_id}")


def _complete_checkout_status():
    """CHK-033's fixture: reuse _complete_checkout's create->complete round
    trip, but return the completed CHECKOUT response itself (not the order) --
    checkout-complete-bad-status targets POST /checkout-sessions/{id}/complete,
    and _complete_checkout already returns exactly that response."""
    completed = _complete_checkout()
    if completed is None:
        return 0, None
    return 200, completed


def _complete_checkout():
    """A full create -> complete round trip with a real (token) credential —
    the same mock_payment_handler success path validate_golden_0825_battery.py
    uses. Returns the complete_checkout response, or None if the fixture
    itself failed (an ERROR, not a row verdict)."""
    st, checkout = _create_checkout()
    if st != 201 or not isinstance(checkout, dict):
        return None
    st2, completed = http("POST", f"/checkout-sessions/{checkout['id']}/complete", {
        "payment": {"instruments": [{
            "id": "instr_1", "handler_id": "mock_payment_handler", "type": "token",
            "display": {"brand": "Visa", "last_digits": "1234"},
            "credential": {"type": "token", "token": "success_token"},
        }]},
        "risk_signals": {},
    })
    if st2 != 200 or not isinstance(completed, dict):
        return None
    return completed


# ---------------------------------------------------------------------------
# predicates (self-referenced rows — SIG-008, PAY-011/012)
# ---------------------------------------------------------------------------


def p_keys_published(status, body):
    """SIG-008: keys[] MUST be published at the TOP LEVEL of the profile
    document (a sibling of `ucp`, never nested inside it — R14/R8). The
    oracle cannot judge this (profile.json marks `keys` optional), so this
    predicate reads the field directly."""
    if status != 200 or not isinstance(body, dict):
        return False
    keys = body.get("keys")
    return isinstance(keys, list) and len(keys) > 0


def p_no_credential_leak(status, body):
    """PAY-011/PAY-012: a complete_checkout response MUST NOT carry a
    `payment` field that echoes a credential (this golden's clean design
    omits `payment` from the response entirely — the strongest compliant
    posture — but the check only requires that no credential-shaped leak
    is present, matching the actual normative text). Empirically confirmed
    the oracle does not enforce this (see module docstring), so this
    predicate scans the response itself."""
    if status != 200 or not isinstance(body, dict):
        return False
    payment = body.get("payment")
    if payment is None:
        return True
    text = json.dumps(payment)
    return "credential" not in text and "token" not in text


# ---------------------------------------------------------------------------
# the rows
# ---------------------------------------------------------------------------

# kills={rid: [mutant name, …]} (D1-12, B2a): which named mutant proves WHICH register id
# — mandatory for a multi-id row (validate_req_kills.py reds a `shared` attribution at
# 2026-08-25); a single-id row needs none. Each name must be (one of) the row's `mutant`.
Row = namedtuple("Row", "id req_ids evidence doc make_request predicate mutant kills", defaults=(None,))


def _oracle_profile(status, body):
    if status != 200 or not isinstance(body, dict):
        return False, f"discovery fetch failed: status {status}"
    return so.validate_profile(body, version=VERSION, role="business")


def _oracle_against(schema_rel, def_name, op):
    def judge(status, body):
        if status not in (200, 201) or not isinstance(body, dict):
            return False, f"request failed: status {status}"
        return so.validate_against(body, schema_rel, def_name, op=op, version=VERSION,
                                    direction="response")
    return judge


def _oracle_root(schema_rel, op):
    """P3 wave 3: validate a payload against a ROOT schema (no --def) -- for
    CART-*/CHK-*/ORD-* rows, whose fields (line_items, currency, totals,
    fulfillment.expectations/events) live on the base checkout/cart/order
    schemas themselves, not an extension's combined def like the FUL-*/CNST-*
    rows above."""
    def judge(status, body):
        if status not in (200, 201) or not isinstance(body, dict):
            return False, f"request failed: status {status}"
        return so.validate_root(body, schema_rel, op=op, version=VERSION,
                                 direction="response")
    return judge


LEAF_VERSION = "2026-04-08"
LEAF_PATH = f"/.well-known/ucp/{LEAF_VERSION}"


def p_leaf_version_matches_key(status, body):
    """OVR-069 (the platform-side verification, played here by this check):
    the profile fetched from the supported_versions URI for key 2026-04-08
    carries ucp.version == that key."""
    if status != 200 or not isinstance(body, dict):
        return False, f"leaf not served: {status}"
    got = body.get("version")   # 04-08 documents are bare: top-level `version`
    return got == LEAF_VERSION, f"leaf version={got!r} (supported_versions key {LEAF_VERSION!r})"


def p_leaf_has_no_supported_versions(status, body):
    """OVR-009: a version-specific (leaf) profile MUST NOT contain a
    supported_versions field -- at the top level or inside ucp."""
    if status != 200 or not isinstance(body, dict):
        return False, f"leaf not served: {status}"
    where = [loc for loc, obj in (("top-level", body), ("ucp", body.get("ucp") or {}))
             if isinstance(obj, dict) and "supported_versions" in obj]  # bare doc; `ucp` checked defensively
    return not where, ("leaf carries no supported_versions" if not where
                       else f"leaf carries supported_versions at {where}")


def _oracle_error_envelope(expected_status, expected_code):
    """A judge for error responses: the expected HTTP status, a UCP error
    envelope the official oracle accepts (error_response.json), and the
    expected first message code."""
    def judge(status, body):
        if status != expected_status:
            return False, f"expected HTTP {expected_status}, got {status}: {str(body)[:120]!r}"
        if not isinstance(body, dict) or "ucp" not in body:
            return False, f"not a UCP error envelope: {str(body)[:120]!r}"
        ok, detail = so.validate_root(body, "schemas/common/types/error_response.json",
                                      op="read", version=VERSION, direction="response")
        if not ok:
            return False, f"error_response.json rejects the envelope: {detail[:160]}"
        code = (body.get("messages") or [{}])[0].get("code")
        if code != expected_code:
            return False, f"first message code {code!r}, expected {expected_code!r}"
        return True, f"HTTP {status} UCP error envelope, code {code}"
    return judge


def _create_checkout_without_destination_type():
    body = {
        "line_items": [{"item": {"id": "bouquet_roses"}, "quantity": 1}],
        "fulfillment": _fulfillment_block(),
    }
    for m in body["fulfillment"]["methods"]:
        for d in m["destinations"]:
            d.pop("type", None)
    return http("POST", "/checkout-sessions", body)


def p_destination_typed(status, body):
    """FUL-030 on the RESPONSE after a request that omitted `type`: 201 and every
    destination carries the const discriminator (the business defaulted it)."""
    if status != 201 or not isinstance(body, dict):
        return False, f"create was not 201: {status} {str(body)[:120]!r}"
    dests = [d for m in (body.get("fulfillment") or {}).get("methods", []) for d in (m.get("destinations") or [])]
    if not dests:
        return False, "no destinations in the response"
    bad = [d for d in dests if d.get("type") != "shipping_address"]
    return not bad, ("every destination typed shipping_address" if not bad
                     else f"untyped/mistyped destinations: {bad}")


def _rejected_messages(body):
    return [m for m in (body.get("messages") or []) if m.get("code") == "discount_code_rejected"]


def p_rejected_code_surfaced(status, body):
    """DSC-007: INVALID_CODE -> 201; absent from discounts.applied, and one
    messages[] entry names it.

    The echo of the rejected code in `discounts.codes` is NOT graded, here or
    anywhere (decision 49, AMB-014): it rests on example narrative alone. Nor is
    the message `path` required to name `codes`, which would grade the echo by
    another route: 2026-08-25 constrains the FORM of `path` (an RFC 9535 JSONPath
    relative to the response root) and leaves the field optional, so the code is
    looked for where the register row puts it, in the message itself.
    """
    if status != 201 or not isinstance(body, dict):
        return False, f"create was not 201: {status} {str(body)[:120]!r}"
    disc = body.get("discounts") or {}
    if any(a.get("code") == "INVALID_CODE" for a in (disc.get("applied") or [])):
        return False, "rejected code appears in discounts.applied"
    msgs = _rejected_messages(body)
    named = [m for m in msgs if "INVALID_CODE" in str(m.get("content", ""))
             or "INVALID_CODE" in str(m.get("path", ""))]
    if not named:
        return False, f"no discount_code_rejected message naming the code: {body.get('messages')!r}"
    return True, f"rejected code surfaced: {named[0]}"


def p_accept_one_reject_one(status, body):
    """DSC-030: 10OFF + INVALID_CODE -> only 10OFF applied; INVALID_CODE in
    messages[], not in applied."""
    if status != 201 or not isinstance(body, dict):
        return False, f"create was not 201: {status} {str(body)[:120]!r}"
    disc = body.get("discounts") or {}
    applied = [a.get("code") for a in (disc.get("applied") or [])]
    if applied != ["10OFF"]:
        return False, f"applied should be exactly ['10OFF'], got {applied}"
    msgs = _rejected_messages(body)
    if len(msgs) != 1 or "INVALID_CODE" not in msgs[0].get("content", ""):
        return False, f"expected exactly one rejection message for INVALID_CODE: {body.get('messages')!r}"
    return True, "valid code applied, invalid code rejected via messages[]"


CHECKS = [
    # D3-04 (C3 envelope on every error + R15 + C3b + DSC-007/030). Each row's
    # mutant is a BEHAVIOR row (defects_config.json behavior_mutants[]): the
    # golden's guard takes the inherited (violating) branch while armed.
    Row("ERR-028.unknown-route", ["ERR-028", "ERR-029", "ERR-030"], "fixture-schema",
        "An unknown route is answered with a UCP error envelope (404 not_found), "
        "validated by the official oracle against error_response.json -- not a "
        "framework body.",
        lambda: http("GET", "/nope"),
        _oracle_error_envelope(404, "not_found"),
        "unknown_route_plain_404",
        # a plain framework 404 drops the whole envelope: no `ucp` (ERR-028), no
        # status "error" (ERR-029), no messages[] (ERR-030) — one mutant, three ids, each
        # declared (D1-12)
        kills={"ERR-028": ["unknown_route_plain_404"], "ERR-029": ["unknown_route_plain_404"],
               "ERR-030": ["unknown_route_plain_404"]}),
    Row("ERR-028.validation-422", ["ERR-028", "ERR-029", "ERR-030"], "fixture-schema",
        "A request the business's models cannot represent (a non-reverse-DNS "
        "consent purpose key, buyer_consent.json $defs.consent propertyNames) is a "
        "422 invalid_request envelope -- ledger R15 closes: no bare 500.",
        lambda: _create_checkout_with_consent_key("not a reverse dns key"),
        _oracle_error_envelope(422, "invalid_request"),
        "consent_bad_key_500",
        kills={"ERR-028": ["consent_bad_key_500"], "ERR-029": ["consent_bad_key_500"],
               "ERR-030": ["consent_bad_key_500"]}),
    Row("FUL-030.omit-type", ["FUL-030"], "self-referenced",
        "C3b: when the platform omits destinations[].type (ucp_request: optional) "
        "the business defaults it per method and the response carries the const "
        "discriminator shipping_address.",
        _create_checkout_without_destination_type,
        p_destination_typed,
        "destination_type_required_on_request"),
    Row("DSC-007", ["DSC-007"], "self-referenced",
        "Rejected codes are communicated via the messages[] array.",
        lambda: _create_checkout_with_discount(["INVALID_CODE"]),
        p_rejected_code_surfaced,
        "discount_reject_silent"),
    Row("DSC-030", ["DSC-030"], "self-referenced",
        "Accept-one-reject-one: with a valid and an invalid code only the valid "
        "discount is applied; the rejected one appears in messages[], not applied.",
        lambda: _create_checkout_with_discount(["10OFF", "INVALID_CODE"]),
        p_accept_one_reject_one,
        "discount_reject_silent"),
    # D3-03 (C3 supported_versions + the 2026-04-08 leaf, decision 18): the
    # root profile's supported_versions names the leaf; these two rows grade
    # the LEAF document itself. Both self-referenced: the 04-08 profile schema
    # accepts any dated ucp.version and does not know supported_versions, so no
    # oracle call can reject either mutant (see defects_config.json's
    # self_referenced_mutants leaf_* entries).
    Row("OVR-069", ["OVR-069"], "self-referenced",
        "A profile fetched from a supported_versions URI MUST carry a version "
        "(bare 04-08 document: top-level `version`) equal to the "
        "supported_versions key it was selected under.",
        lambda: http("GET", LEAF_PATH),
        p_leaf_version_matches_key,
        "leaf_wrong_version"),
    Row("OVR-009", ["OVR-009"], "self-referenced",
        "A version-specific (leaf) profile served from a supported_versions URI "
        "MUST NOT contain a supported_versions field.",
        lambda: http("GET", LEAF_PATH),
        p_leaf_has_no_supported_versions,
        "leaf_carries_supported_versions"),
    Row("SIG-007", ["SIG-007"], "fixture-schema",
        "Public keys MUST be represented using JWK (RFC 7517).",
        lambda: http("GET", "/.well-known/ucp"),
        _oracle_profile,
        "sdkdrop-jwk-missing-crv"),
    Row("SIG-008", ["SIG-008"], "self-referenced",
        "Public keys are published in the signer's profile at the canonical "
        "top-level keys[] location.",
        lambda: http("GET", "/.well-known/ucp"),
        lambda status, body: (p_keys_published(status, body),
                               "keys[] present at top level" if p_keys_published(status, body)
                               else "top-level keys[] missing or empty"),
        "sig-keys-not-published"),
    Row("PAY-011", ["PAY-011"], "self-referenced",
        "Credentials flow Platform -> Business only; businesses MUST NOT "
        "echo credentials back in responses.",
        lambda: _status_body(_complete_checkout()),
        lambda status, body: (p_no_credential_leak(status, body),
                               "no credential leak" if p_no_credential_leak(status, body)
                               else "credential-shaped data leaked into the response"),
        "pay-credential-leaked-in-response"),
    Row("PAY-012", ["PAY-012"], "self-referenced",
        "Token credential value MUST NOT be echoed in responses "
        "(token field is omit-on-response).",
        lambda: _status_body(_complete_checkout()),
        lambda status, body: (p_no_credential_leak(status, body),
                               "no token leak" if p_no_credential_leak(status, body)
                               else "token value leaked into the response"),
        "pay-credential-leaked-in-response"),
    Row("FUL-003", ["FUL-003"], "fixture-schema",
        "A fulfillment_method MUST include id, type, and line_item_ids "
        "(type is OPEN vocabulary at 08-25 -- no enum -- positively proven "
        "below, not just left unasserted).",
        _create_checkout,
        _oracle_against("schemas/shopping/fulfillment.json", "dev.ucp.shopping.checkout", "create"),
        "fulfillment-drop-method-id"),
    Row("FUL-007", ["FUL-007"], "fixture-schema",
        "A fulfillment_group MUST include id and line_item_ids.",
        _create_checkout,
        _oracle_against("schemas/shopping/fulfillment.json", "dev.ucp.shopping.checkout", "create"),
        "fulfillment-group-drop-id"),
    Row("FUL-008", ["FUL-008"], "fixture-schema",
        "A fulfillment_option MUST include id, title, and totals.",
        _create_checkout,
        _oracle_against("schemas/shopping/fulfillment.json", "dev.ucp.shopping.checkout", "create"),
        "fulfillment-option-drop-title"),
    Row("FUL-030", ["FUL-030"], "fixture-schema",
        "A shipping_destination MUST include id and type (type is a "
        "required const discriminator \"shipping_address\"). NOTE: this row "
        "shares its mutant with the R11 battery's own SDK-drop-family entry "
        "(sdkdrop-discriminator-array-retype), which drops `type` only -- it "
        "kill-tests the discriminator half of the MUST directly. The `id` "
        "half is asserted on every clean baseline above (the fixture always "
        "carries destinations[0].id) but has no dedicated mutant of its own "
        "this wave (P-7: reusing a proven mutant over minting a near-"
        "duplicate one for the row's other half).",
        _create_checkout,
        _oracle_against("schemas/shopping/fulfillment.json", "dev.ucp.shopping.checkout", "create"),
        "sdkdrop-discriminator-array-retype"),
    Row("CNST-001", ["CNST-001"], "fixture-schema",
        "A consent_purpose object MUST include granted, source, and "
        "description (an OBJECT, never a bare boolean).",
        lambda: _create_checkout_with_consent(
            {"granted": True, "source": "platform", "description": "x"}),
        _oracle_against("schemas/shopping/buyer_consent.json", "dev.ucp.shopping.checkout", "create"),
        "consent-purpose-missing-granted"),
    Row("CNST-003", ["CNST-003"], "fixture-schema",
        "consent_purpose.source MUST be exactly \"business\" or \"platform\".",
        lambda: _create_checkout_with_consent(
            {"granted": True, "source": "platform", "description": "x"}),
        _oracle_against("schemas/shopping/buyer_consent.json", "dev.ucp.shopping.checkout", "create"),
        "consent-invalid-source"),

    # P3 wave 3: checkout-lifecycle (CHK-033/CHK-034), cart (CART-029/031/032/033),
    # order (ORD-003/004/005/006/018/019/020) -- all fixture-schema, all judged by
    # _oracle_root against the base cart/checkout/order schema (no extension
    # involved). CHK-034/CART-029 are each ONE register row proven across several
    # ops via several sibling Row entries sharing the same req_ids -- the same
    # multi-check-per-requirement precedent struct_check_08_25.py's PERM-005 sets
    # (two internal checks, one req_id).
    Row("CHK-033", ["CHK-033"], "fixture-schema",
        "Checkout status field enum is constrained to the six lifecycle values.",
        _complete_checkout_status,
        _oracle_root("schemas/shopping/checkout.json", "complete"),
        "checkout-complete-bad-status"),
    Row("CHK-034.create", ["CHK-034"], "fixture-schema",
        "Checkout response MUST include required top-level fields: ucp, id, "
        "line_items, status, currency, totals, links. (create op)",
        _create_checkout,
        _oracle_root("schemas/shopping/checkout.json", "create"),
        "checkout-create-drop-id"),
    Row("CHK-034.read", ["CHK-034"], "fixture-schema",
        "Checkout response MUST include required top-level fields. (read op)",
        _checkout_read_response,
        _oracle_root("schemas/shopping/checkout.json", "read"),
        "checkout-read-drop-totals"),
    Row("CHK-034.update", ["CHK-034"], "fixture-schema",
        "Checkout response MUST include required top-level fields. (update op)",
        _checkout_update_response,
        _oracle_root("schemas/shopping/checkout.json", "update"),
        "checkout-update-drop-line-items"),
    Row("CHK-034.cancel", ["CHK-034"], "fixture-schema",
        "Checkout response MUST include required top-level fields. (cancel op)",
        _checkout_cancel_response,
        _oracle_root("schemas/shopping/checkout.json", "cancel"),
        "checkout-cancel-drop-currency"),

    Row("CART-029.create", ["CART-029"], "fixture-schema",
        "A cart response object MUST include ucp, id, line_items, currency, "
        "and totals. (create op)",
        _create_cart,
        _oracle_root("schemas/shopping/cart.json", "create"),
        "cart-create-drop-id"),
    Row("CART-029.read", ["CART-029"], "fixture-schema",
        "A cart response object MUST include required top-level fields. (read op)",
        _cart_read_response,
        _oracle_root("schemas/shopping/cart.json", "read"),
        "cart-read-drop-totals"),
    Row("CART-029.update", ["CART-029"], "fixture-schema",
        "A cart response object MUST include required top-level fields. (update op)",
        _cart_update_response,
        _oracle_root("schemas/shopping/cart.json", "update"),
        "cart-update-drop-line-items"),
    Row("CART-029.cancel", ["CART-029"], "fixture-schema",
        "A cart response object MUST include required top-level fields. (cancel op)",
        _cart_cancel_response,
        _oracle_root("schemas/shopping/cart.json", "cancel"),
        "cart-cancel-drop-currency"),
    Row("CART-031", ["CART-031"], "fixture-schema",
        "Each cart line item MUST include id, item, quantity, and totals.",
        _create_cart,
        _oracle_root("schemas/shopping/cart.json", "create"),
        "cart-line-item-drop-quantity"),
    Row("CART-032", ["CART-032"], "fixture-schema",
        "Line item quantity MUST be an integer of at least 1.",
        _create_cart,
        _oracle_root("schemas/shopping/cart.json", "create"),
        "cart-quantity-below-minimum"),
    Row("CART-033", ["CART-033"], "fixture-schema",
        "Each line item's item MUST include id, title, and price.",
        _create_cart,
        _oracle_root("schemas/shopping/cart.json", "create"),
        "cart-item-drop-price"),

    Row("ORD-003", ["ORD-003"], "fixture-schema",
        "order.currency is REQUIRED on the order entity.",
        _order_response,
        _oracle_root("schemas/shopping/order.json", "read"),
        "order-drop-currency"),
    Row("ORD-004", ["ORD-004"], "fixture-schema",
        "line_items is REQUIRED on the order entity.",
        _order_response,
        _oracle_root("schemas/shopping/order.json", "read"),
        "order-drop-line-items"),
    Row("ORD-005", ["ORD-005"], "fixture-schema",
        "Each order line item requires id, item, quantity, totals, and status.",
        _order_response,
        _oracle_root("schemas/shopping/order.json", "read"),
        "order-line-item-drop-status"),
    Row("ORD-006", ["ORD-006"], "fixture-schema",
        "Line item quantity requires total and fulfilled (non-negative integers).",
        _order_response,
        _oracle_root("schemas/shopping/order.json", "read"),
        "order-quantity-drop-fulfilled"),
    Row("ORD-018", ["ORD-018"], "fixture-schema",
        "Each expectation requires id, line_items, method_type, and destination.",
        _order_response,
        _oracle_root("schemas/shopping/order.json", "read"),
        "order-expectation-drop-method-type"),
    Row("ORD-019", ["ORD-019"], "fixture-schema",
        "Each fulfillment event requires id, occurred_at, type, and line_items.",
        _order_response_after_shipping,
        _oracle_root("schemas/shopping/order.json", "read"),
        "order-event-drop-occurred-at"),
    # ORD-020's clause lives on order_confirmation.json (#L7), a type the 08-25 corpus
    # $refs from exactly ONE place -- checkout.json:138, the `order` member of the
    # checkout-completion response. order.json never references it, so this row is
    # graded on POST /checkout-sessions/{id}/complete against checkout.json's `complete`
    # op (the pair CHK-033 above already uses), never on GET /orders/{id} against
    # order.json, whose own root required[] is ORD-003/ORD-004's array.
    Row("ORD-020", ["ORD-020"], "fixture-schema",
        "Order confirmation (the checkout-completion response's `order` member) "
        "requires id and permalink_url.",
        _complete_checkout_status,
        _oracle_root("schemas/shopping/checkout.json", "complete"),
        "order-confirmation-drop-permalink"),

    # P3 wave 4: discount (checkout_service.py's real code-based discount
    # engine) and totals (the same checkout wire response's totals[] array).
    # DSC-020/023/026 are judged against the discount extension's combined
    # def (dev.ucp.shopping.checkout) -- bare checkout.json's
    # additionalProperties policy leaves an unknown `discounts` key
    # unchecked, exactly the reason discount-negative-amount's own
    # defects_config.json note already gives. TOT-005/006/014/015/020 are
    # judged against bare checkout.json (oracle_root) since totals[] lives on
    # the base schema itself, matching CHK-034/CART-029's own precedent.
    Row("DSC-020", ["DSC-020"], "fixture-schema",
        "Discount amounts in discounts.applied MUST be positive integers "
        "(the value of the discount).",
        lambda: _create_checkout_with_discount(["10OFF"]),
        _oracle_against("schemas/shopping/discount.json", "dev.ucp.shopping.checkout", "create"),
        "discount-negative-amount"),
    Row("DSC-023", ["DSC-023"], "fixture-schema",
        "An applied_discount object MUST include title and amount.",
        lambda: _create_checkout_with_discount(["10OFF"]),
        _oracle_against("schemas/shopping/discount.json", "dev.ucp.shopping.checkout", "create"),
        "discount-applied-drop-title"),
    Row("DSC-026", ["DSC-026"], "fixture-schema",
        "An allocation object MUST include path and amount.",
        lambda: _create_checkout_with_discount(["10OFF"]),
        _oracle_against("schemas/shopping/discount.json", "dev.ucp.shopping.checkout", "create"),
        "discount-allocation-drop-path"),
    Row("TOT-014", ["TOT-014", "DSC-021"], "fixture-schema",
        "Subtractive well-known totals types (discount, items_discount) "
        "MUST have negative amounts (checkout/index.md's TOT-014 and "
        "discount.md's DSC-021 state the identical schema-enforced rule for "
        "the discount type specifically -- one requirement, two register "
        "ids, one check, matching CHK-034's own multi-id precedent. The "
        "sibling sentence at discount.md L319-320, that discounts.applied "
        "amounts are POSITIVE, is a different requirement and is carried by "
        "DSC-020 with its own discount-negative-amount mutant).",
        lambda: _create_checkout_with_discount(["10OFF"]),
        _oracle_root("schemas/shopping/checkout.json", "create"),
        "totals-discount-amount-not-negative",
        # one schema-enforced rule under two ids (D1-12: each declares the same mutant)
        kills={"TOT-014": ["totals-discount-amount-not-negative"],
               "DSC-021": ["totals-discount-amount-not-negative"]}),
    Row("TOT-015", ["TOT-015"], "fixture-schema",
        "Additive well-known totals types (subtotal, fulfillment, tax, fee) "
        "MUST have non-negative amounts.",
        _create_checkout,
        _oracle_root("schemas/shopping/checkout.json", "create"),
        "totals-fulfillment-amount-negative"),
    Row("TOT-005", ["TOT-005"], "fixture-schema",
        "Exactly one totals entry of type \"subtotal\" MUST be present.",
        _create_checkout,
        _oracle_root("schemas/shopping/checkout.json", "create"),
        "totals-missing-subtotal"),
    Row("TOT-006", ["TOT-006"], "fixture-schema",
        "Exactly one totals entry of type \"total\" MUST be present.",
        _create_checkout,
        _oracle_root("schemas/shopping/checkout.json", "create"),
        "totals-missing-total"),
    Row("TOT-020", ["TOT-020"], "fixture-schema",
        "Each top-level totals entry requires both type and amount.",
        _create_checkout,
        _oracle_root("schemas/shopping/checkout.json", "create"),
        "totals-entry-drop-type"),
]


def _status_body(resp):
    """Adapt _complete_checkout()'s Optional[dict] return (None on fixture
    failure) into the (status, body) shape every judge() expects."""
    if resp is None:
        return 0, None
    return 200, resp


# FUL-003 positively proves open vocabulary as a SEPARATE, non-kill-tested
# assertion layered onto the row above (there is no schema `enum` to mutate
# against, so this has no battery mutant of its own -- it is evidence FOR the
# row, not a second row). Run inline in run() rather than the ROWS table.


def run():
    """Boot ONE golden-0825 instance (defects mode on, own port/state), run
    every row's clean -> arm -> armed -> disarm -> restored cycle, tear down.
    Returns (results: list[(Row, verdict, detail)], open_vocab_ok: bool|None)."""
    with tempfile.TemporaryDirectory(prefix="ucp_golden_check_08_25_") as tmp:
        tmp = pathlib.Path(tmp)
        db_dir = tmp / "db"
        state_file = tmp / "defects_state.json"
        g = Golden(db_dir, defects_config=DEFECTS_CONFIG, state_file=state_file)
        g.start()
        try:
            results = []
            for row in CHECKS:
                arm(state_file, None)
                c_status, c_body = row.make_request()
                c_ok, c_detail = row.predicate(c_status, c_body)
                if not c_ok:
                    results.append((row, "CLEAN-FAILED", f"unmutated golden already fails: {c_detail}"))
                    continue

                arm(state_file, row.mutant)
                a_status, a_body = row.make_request()
                a_ok, a_detail = row.predicate(a_status, a_body)
                arm(state_file, None)

                if a_ok:
                    results.append((row, "SURVIVED", f"mutant {row.mutant!r} did not deviate: {a_detail}"))
                    continue

                r_status, r_body = row.make_request()
                r_ok, r_detail = row.predicate(r_status, r_body)
                if not r_ok:
                    results.append((row, "RESTORE-FAILED", f"disarmed but still red: {r_detail}"))
                    continue

                results.append((row, "KILLED", a_detail))

            # FUL-003's open-vocabulary positive proof (no mutant: nothing to
            # kill-test against an absent `enum` -- this demonstrates the row's
            # OWN text ("Businesses MAY use additional values"), corroborated
            # by the oracle accepting a non-well-known type value verbatim.
            arm(state_file, None)
            ov_status, ov_body = _create_checkout_open_vocab_fulfillment_type()
            ov_ok, ov_detail = _oracle_against(
                "schemas/shopping/fulfillment.json", "dev.ucp.shopping.checkout", "create"
            )(ov_status, ov_body)
            method_type_echoed = (
                isinstance(ov_body, dict)
                and (ov_body.get("fulfillment") or {}).get("methods", [{}])[0].get("type") == "digital_download"
            )
            open_vocab_ok = ov_ok and method_type_echoed
            open_vocab_detail = (
                "non-well-known type 'digital_download' accepted and echoed verbatim"
                if open_vocab_ok else f"open-vocabulary proof failed: {ov_detail}"
            )
        finally:
            g.stop()
    return results, (open_vocab_ok, open_vocab_detail)


BLOCKED = [
    ("SIG-044..049 (WBA-shape)",
     "golden's ucp_signing.py explicitly implements the default-UCP signing "
     "regime only (ucp_signing.py:318-323: 'does not parse WBA-shape component "
     "parameters'); no Signature-Agent header, no tag=web-bot-auth, no member-"
     "keyed keyid thumbprint binding anywhere in the golden. Building WBA-shape "
     "support is a new signing MODE, not minimal wiring -- out of this wave's "
     "budget."),
    ("SIG-050 (EdDSA signature encoding)",
     "the golden's only live signing path is outbound webhook delivery "
     "(services/checkout_service.py _notify_webhook), which CAN use an "
     "Ed25519 key (webhook_signer.py already supports it via "
     "--webhook_signing_key) -- but (a) capturing it needs a receiver harness "
     "plus platform.webhook_url plumbing (routes/ucp_implementation.py's "
     "extract_webhook_url fetches a caller-hosted platform profile), and (b) "
     "more fundamentally, defects.py's middleware patches served RESPONSE "
     "bodies only, never outbound client requests the server itself signs -- "
     "no battery mutant can arm/disarm a defect on this signing path without "
     "a second engine hook point, a real feature addition beyond 'minimal "
     "server-side support'."),
    ("PAY-020/021/024 (payment_credential/card_credential/token_credential "
     "required-field shape)",
     "these are REQUEST-side obligations (the credential the platform sends), "
     "which has no natural fit in the R11 battery's response-mutation "
     "arm/disarm idiom (defects.py mutates what the server SERVES, never what "
     "a caller SENDS). Empirically found while probing (2026-08-31): a "
     "credential missing `type` crashes complete_checkout with an unhandled "
     "pydantic ValidationError -> bare 500 (routes/ucp_implementation.py:225, "
     "PaymentCreateRequest(**payment) re-validates an already-FastAPI-parsed "
     "body a second time) instead of a clean 4xx -- the SAME exception-"
     "handling gap class STATUS.md already documents for buyer_consent (R10a) "
     "and rules out of scope for a schema-migration pass; recorded as a new "
     "finding in GAP-LEDGER-0825.md, not fixed here."),
    ("PAY-022 (card_credential MUST NOT be used for checkout) + "
     "pan_credential/network_token_credential successors",
     "PAY-022 is testability=manual in the register (not testable) and R9 "
     "already flags it a retirement candidate. No register rows exist yet for "
     "the successor schemas (pan_credential.json/network_token_credential.json "
     "-- PAY-021's own notes recommend a follow-up completeness pass, not "
     "added here per the carry-forward-only scope of that pass). Authoring "
     "NEW register rows is an L2/newsurface-lane task, out of this convert-"
     "existing-rows wave; empirically, the golden's payment logic "
     "(_process_payment) also only recognizes the RETIRED card/token "
     "discriminators, zero support for pan/network_token, so even a "
     "successor-schema check would have nothing real to grade yet."),
    ("ORD-008/ORD-034 (order adjustment required-field shape / settled-measure "
     "conditional)",
     "this golden has no code path that ever produces an order adjustment -- "
     "ship_order (the only order-mutation route besides the unexercised PUT "
     "/orders/{id}) only appends fulfillment events, never adjustments "
     "(services/checkout_service.py has no returns/refunds/exchanges logic at "
     "all). PUT /orders/{id} accepts a caller-supplied order document "
     "verbatim (STATUS.md: 'no schema validation was proven for that path'), "
     "so fabricating an adjustment through it would be testing the platform's "
     "own echo, not a business-authored response -- the same kind of "
     "not-a-real-target problem the fixture_only lane exists for, but "
     "adjustment.json has no natural request-side host either (unlike "
     "location_serves.json's dedicated fixture route). Building organic "
     "adjustment support is a real feature addition (a return/refund flow), "
     "out of a schema-migration-conversion wave's budget; recorded here, not "
     "silently skipped."),
    ("DSC-003/004/005/007 (discount-code replacement / clear-with-empty-array "
     "/ case-insensitive-match / rejected-code-messaging semantics)",
     "each is a genuine live behavior this golden implements correctly "
     "(checkout_service.py rebuilds discounts.applied from scratch on every "
     "recalculation -- 'discounts.applied = None' before the codes loop -- "
     "and discount_map keys are upper()-cased both sides), but none is a "
     "single-request schema violation defects.py's response-patch grammar "
     "can arm/disarm: proving replacement/clearing needs two real requests "
     "(create then update) and a mutant that forges an accumulation bug on "
     "the SECOND response; proving rejection-messaging needs a submitted "
     "code with no matching row in discounts.csv and an assertion on "
     "messages[] this golden's discount engine does not currently populate "
     "(silently drops non-matching codes -- a real, DIFFERENT finding, "
     "recorded as a new GAP-LEDGER-0825.md row rather than converted around "
     "this wave). Left for a follow-up wave with a two-request Row idiom, "
     "not attempted here to keep this wave to the proven single-arm-cycle "
     "pattern every other row in this file uses."),
    ("DSC-006/DSC-008/DSC-012/DSC-029 (discounts.applied contents / "
     "automatic-discount flag)",
     "this golden's discount engine (services/checkout_service.py) only "
     "implements code lookup against discounts.csv -- there is no "
     "automatic-discount code path (AppliedDiscount(...) never sets "
     "automatic=True). (The code-REJECTION path exists since D3-04: DSC-007 "
     "and DSC-030 are converted above, kill-tested by the discount_reject_silent "
     "behavior row.) DSC-006/DSC-029 are the same quote duplicated under "
     "two ids (discount.md#L140 appears verbatim in both the Request and "
     "Response subsections) and would only restate DSC-020's/DSC-023's own "
     "positive evidence without a new mutant to kill-test."),
    ("DSC-018/DSC-019 (items_discount classification / line-item-totals "
     "sum invariant)",
     "this golden's one allocation always points at "
     "\"$.totals[?(@.type=='subtotal')]\" (services/checkout_service.py, "
     "hardcoded), never at a line item or fee/shipping target, so it never "
     "produces an items_discount total or a line_items[].totals[type="
     "items_discount] entry to sum -- same not-organically-produced doctrine "
     "as ORD-008/034 above."),
    ("DSC-022 (sum of allocations[].amount equals applied_discount.amount)",
     "trivially true by construction (checkout_service.py always emits "
     "exactly one allocation whose amount equals the discount's own amount) "
     "-- not a meaningful kill-test with only one allocation ever produced."),
    ("DSC-024/DSC-025 (applied_discount.method enum / priority minimum)",
     "AppliedDiscount(...) in checkout_service.py never sets either field "
     "(only code/title/amount/allocations), so no wire response ever "
     "carries method or priority to mutate."),
    ("DSC-027/DSC-028 (discounts.applied is response-only / discounts is "
     "omitted from the complete request)",
     "REQUEST-side obligations (what the platform must NOT send) -- "
     "defects.py mutates only served RESPONSE bodies, the same "
     "PAY-020/021/024 no-natural-fit reason already recorded above."),
    ("TOT-004 (unknown totals type MUST include display_text)",
     "this golden only ever emits the well-known subtotal/fulfillment/"
     "discount/total types (services/checkout_service.py's "
     "_enrich_and_recalculate); no code path constructs a custom type."),
    ("TOT-017/TOT-019 (totals[].lines[] sub-line sum invariant / required "
     "shape)",
     "this golden never populates a `lines[]` sub-breakdown on any totals "
     "entry -- TotalResponse(...) is constructed without it everywhere in "
     "checkout_service.py."),
    ("TOT-021 (price.json requires amount and currency)",
     "grepped clean across the whole 08-25 corpus (conformance/.vendor/"
     "ucp-2026-08-25/source/schemas/): price.json is referenced ONLY by "
     "price_range.json, a catalog-only type. This golden implements no "
     "catalog capability at all (no /catalog/* route) -- checkout/cart/"
     "order line items carry a bare amount.json integer (verified live "
     "2026-09-01: line_items[0].item.price is 3500, not an {amount, "
     "currency} object), so no wire response this golden serves ever "
     "carries a price.json-shaped value to mutate."),
]


def per_id_kills(row, verdict):
    """{rid: {declared, killed}} (D1-12): a single-id row's declared kill is its mutant;
    a multi-id row's are kills[rid] (each name must be the row's mutant)."""
    names = list(row.mutant) if isinstance(row.mutant, (list, tuple)) else [row.mutant]
    out = {}
    for rid in row.req_ids:
        if row.kills and rid in row.kills:
            declared = list(row.kills[rid])
            rogue = [n for n in declared if n not in names]
            if rogue:
                raise ValueError(f"{row.id}: kills[{rid}] names a mutant the row does not arm: {rogue}")
        elif len(row.req_ids) == 1:
            declared = list(names)
        else:
            declared = []
        out[rid] = {"declared": declared, "killed": list(declared) if verdict == "KILLED" else []}
    return out


def main():
    try:
        _require_oracle()
    except OracleUnavailable as e:
        print(f"golden_check_08_25: SKIP -- {e}")
        return 2
    record = None
    if "--record" in sys.argv:
        record = sys.argv[sys.argv.index("--record") + 1]

    results, (open_vocab_ok, open_vocab_detail) = run()
    allok = True
    for row, verdict, detail in results:
        ok = verdict == "KILLED"
        allok = allok and ok
        print(f"  {'✓' if ok else '✗'} {row.id} ({row.evidence}): {verdict} — {detail[:100]}")
    if record:      # D1-12: per-id kill record for validate_req_kills.py
        rec = {"module": "golden_check_08_25", "served_version": VERSION,
               "per_id": {row.id: per_id_kills(row, verdict) for row, verdict, _d in results}}
        pathlib.Path(record).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(record).write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    print(f"  {'✓' if open_vocab_ok else '✗'} FUL-003 open-vocabulary proof: {open_vocab_detail}")
    allok = allok and open_vocab_ok

    print("\nBLOCKED this wave (never a vacuous check — reasons, not silence):")
    for row_ids, reason in BLOCKED:
        print(f"  - {row_ids}: {reason}")

    print("\nPASS" if allok else "\nFAIL")
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
