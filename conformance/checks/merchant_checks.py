#!/usr/bin/env python3
"""
merchant_checks.py — capability-adaptive, context-driven checks for ANY UCP server.

Unlike the reference-server suite (which hard-codes Flower Shop seeded data to prove
the engine), these checks take a MerchantCtx and adapt to the server:
  * `capability=None` checks are core (run on every server);
  * a check with a `capability` runs only if the server DECLARES it, else not-applicable;
  * a check listing `needs` (config keys / a product) runs only if that data is
    available (auto-discovered or from --config), else not-tested.

Each check is still mutation kill-rate-validated (clean-pass + catches its defects).
The verdict denominator is the APPLICABLE testable MUSTs, so a lean server scores
honestly. Data-dependent negative cases (out-of-stock, failing token, discount codes)
come from the optional merchant config.
"""
import sys, uuid, json, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from engine import Resp, fetch, mutate, mcp_call, mcp_call_raw, a2a_call, CLEAN, DEVIATION   # noqa: E402
from verdict_gate import CheckResult, INCONCLUSIVE          # noqa: E402
from wire_shapes import shapes_for, base_headers, ShapeUnsupported   # noqa: E402

# Reviewed applicable versions for every check below whose OWN `versions=` kwarg is
# None (the default) — see area_fulfillment.py's identical marker for the full
# rationale (PLAN-0825 "Check conversion phase" doctrine; hand-curated, never a
# formula: `[v for v in VERSIONS if v != "2026-08-25"]` would repeat this exact bug
# the moment a 5th version lands). WITHOUT this marker, matrix.py's attribution()
# falls back to "every pinned version" (file_targets, since this filename carries no
# version token) — so the moment 2026-08-25's register landed, 53 of this file's
# checks silently started counting there too, unreviewed (spec_versions.py's
# REGISTER_ONLY_VERSIONS docstring: "51 checks (26 live-wire!) ... auto-attributed
# the moment its register existed, none reviewed"). A check with its own explicit
# `versions=(...)` is unaffected either way (its own tuple always wins over this
# module fallback) — this marker only closes the gap for the versions=None majority.
VERSIONS = ("2026-01-11", "2026-01-23", "2026-04-08")
# D1-15 (C4-A): the core checks whose 2026-08-25 quote was RE-READ against the pinned
# 08-25 register (identical sentence, relocated source, or — CHK-025 — a branch the
# predicate already takes via wire_shapes.completion_ok) carry this explicit tuple:
# attributed at 08-25 by matrix.py, graded on golden-0825 by the merchant-0825 gate
# against its pinned skip population, per-id kills where a check cites two ids.
# Not converted here: CHK-048 (D1-16a, with CHK-078/079), DSC-006 / CHK-017 (D2-11a nokw).
V_0825 = VERSIONS + ("2026-08-25",)

STATUS_ENUM = {"incomplete", "requires_escalation", "ready_for_complete",
               "complete_in_progress", "completed", "canceled"}

class MCheck:
    def __init__(self, cid, req_ids, keyword, fetch_fn, predicate, mutations,
                 capability=None, needs=(), cfg_needs=(), transport=None, versions=None,
                 req_ids_map=None, kills=None, id_predicates=None):
        self.id, self.req_ids, self.keyword = cid, req_ids, keyword
        self.fetch_fn, self.predicate, self.mutations = fetch_fn, predicate, mutations
        self.capability, self.needs = capability, tuple(needs)
        # cfg_needs = merchant-config keys that must be present to run this check
        # (data-dependent negatives: out-of-stock id, failing payment, etc.)
        self.cfg_needs = tuple(cfg_needs)
        # transport="rest" -> requires a REST shopping transport; if the server offers
        # only mcp/embedded this check is not-applicable (this runner is REST-scoped).
        self.transport = transport
        # versions=("2026-01-23",) -> run ONLY against servers of those spec versions
        # (for register ids whose meaning differs across versions); None = any version.
        self.versions = tuple(versions) if versions else None
        # req_ids_map={"2026-04-08": ["CHK-018"]} -> at those spec versions the SAME
        # behavior is registered under DIFFERENT ids (the 04-08 registers renumbered);
        # [] means the check verifies nothing normative at that version. Used for
        # grading (run_merchant_checks) AND coverage attribution (matrix.py).
        self.req_ids_map = dict(req_ids_map) if req_ids_map else None
        # kills={"CHK-021": ["set:status=x"], "CHK-025": [...]} (D1-12, B2a): which of the
        # mutations above prove WHICH register id. Mandatory for a multi-id check at
        # 2026-08-25 (validate_req_kills.py reds a `shared` attribution); a single-id
        # check needs none (every mutation is that id's). Hashed into killset_lock.json.
        self.kills = {k: list(v) for k, v in dict(kills).items()} if kills else None
        # id_predicates={"CHK-021": p_complete_binding} (2026-12-22): the register ids that
        # get their OWN verdict instead of the shared one. `kills` above splits kill CREDIT
        # per id; this splits the VERDICT, which it never did, so an id whose requirement a
        # response satisfied inherited the other id's deviation. See per_id_verdicts for the
        # defect this closes (CHK-021 on a spec-MANDATED blocked completion). An id absent
        # here keeps the shared predicate, so this is inert for every check without one.
        self.id_predicates = dict(id_predicates) if id_predicates else None

def per_id_kills(rids, mutations, kills, survivors):
    """{rid: {declared, killed}} for one run (D1-12): a single-id check's declared kills
    are ALL its mutations; a multi-id check's are kills[rid] (nothing when undeclared —
    that is the `shared` state the gate reds). `survivors` = the mutations (as declared)
    that did NOT deviate."""
    out = {}
    surv = set(survivors)
    for rid in rids:
        if kills and rid in kills:
            declared = list(kills[rid])
        elif len(rids) == 1:
            declared = list(mutations)
        else:
            declared = []
        out[rid] = {"declared": declared, "killed": [m for m in declared if m not in surv]}
    return out


def per_id_verdicts(chk, golden, ctx, rids, shared_status, shared_kill_safe, raw_survivors):
    """{rid: (status, kill_safe)} for one run.

    `kills` splits kill CREDIT per register id but it never split the VERDICT: the runner
    appended ONE status for every id the check cites, so an id whose own requirement the
    response SATISFIED inherited the other id's deviation. That is the recorded defect on
    CHK-021 (normative-basis-adjudication-2026-12-07, FLAG CHECK; docs/LIMITATIONS.md
    row 30): `checkout.complete_order` cites CHK-021 (the binding, Complete Checkout is
    served at this verb and path) and CHK-025 (the completion response shape), and a 200
    answering `incomplete` -- which shopping/checkout/index.md L435-L437 MANDATES when an
    Action prevents acceptance -- redded the binding too.

    A check declares `id_predicates={rid: fn}` for any id that needs its own verdict.
    That id is graded with `fn`, against the golden and against the mutants `kills`
    attributes to IT, so kill credit and verdict come from the same place. An id absent
    from `id_predicates` keeps the shared verdict exactly as before, so this is inert for
    every check that does not declare one.

    This is the adjudication's second remedy, one verdict per id, chosen over relaxing the
    shared predicate: that was tried twice on 2026-12-22 and withdrawn both times, because
    two ids wanting different verdicts on one response cannot both be served by one
    predicate. It keeps the check id, which killset_lock.json, reach_report.json,
    review_signoffs.json and the expected_skips registers all key on."""
    pid = per_id_kills(rids, chk.mutations, chk.kills, raw_survivors)
    out = {}
    for rid in rids:
        fn = (getattr(chk, "id_predicates", None) or {}).get(rid)
        if fn is None:
            out[rid] = (shared_status, shared_kill_safe)
            continue
        clean = _call_pred(fn, golden, ctx)
        declared = [_expand_mut(m, ctx) for m in pid[rid]["declared"]]
        surv = [m for m in declared if _call_pred(fn, mutate(golden, m), ctx) != DEVIATION]
        safe = (clean == CLEAN and not surv)
        out[rid] = (clean if (safe or clean == DEVIATION) else INCONCLUSIVE, safe)
    return out

# PLAN-v3 §2.3 skip vocabulary (D1-10): every not-applicable/not-tested status the runner
# emits maps to exactly one class; the merchant gate pins {id: class} per golden in
# checks/expected_skips_<golden>.json and reds on any skip outside that population.
SKIP_CLASSES = ("version-scoped", "transport-not-declared", "capability-not-declared",
                "needs-product", "needs-config", "oracle-unavailable")

def skip_class(status):
    """The §2.3 skip class of a runner status string; None when the check RAN."""
    st = str(status)
    if st.startswith("not-applicable (spec"):
        return "version-scoped"
    if st.startswith("not-applicable (no "):
        return "transport-not-declared"
    if st.startswith("not-applicable"):
        return "capability-not-declared"
    if st.startswith("not-tested (no product"):
        return "needs-product"
    if st.startswith("not-tested (needs config"):
        return "needs-config"
    if st.startswith("not-tested (oracle"):
        return "oracle-unavailable"
    if st.startswith(("not-applicable", "not-tested")):
        return "other"
    return None

def _rids(chk, version):
    """The register ids this check verifies AT this spec version."""
    if chk.req_ids_map and version in chk.req_ids_map:
        return list(chk.req_ids_map[version])
    return list(chk.req_ids)

def _fillme(v):
    """True if a scaffold 'FILL_ME' placeholder survives anywhere inside v."""
    if isinstance(v, str):
        return "FILL_ME" in v
    if isinstance(v, dict):
        return any(_fillme(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_fillme(x) for x in v)
    return False

def _cfg_has(config, dotted):
    """Truthy test for a config key that may be dotted, e.g. 'discount.second_valid_code'.
    A value still carrying a --init 'FILL_ME' placeholder (at any depth) counts as
    ABSENT: an unedited scaffold must yield not-tested (needs config), never a
    verdict from placeholder data (validate_fillme_guard.py pins both directions)."""
    cur = config
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return False
        cur = cur.get(part)
    return bool(cur) and not _fillme(cur)

# ---- request helpers (parameterized by the merchant context) ----------------
# Thin wrappers over checks/wire_shapes.py (PLAN-v3 §2.1): the per-version request
# delta lives THERE (fail-closed on an unreviewed version; the three older versions'
# bodies are frozen byte-for-byte by validate_wire_shapes.py). Kept as names because
# every merchant_checks_* sibling imports them.
def _hdr(idem=None):
    return base_headers(idem)

def _create_payload(ctx, with_fulfillment=False):
    return shapes_for(ctx.version).checkout_create(ctx, with_fulfillment=with_fulfillment)

def profile_resp(ctx):
    return Resp(200, {"Content-Type": "application/json"},
                json.dumps(ctx.profile.get("ucp", ctx.profile)).encode())

def create_resp(ctx):
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST",
                 _create_payload(ctx), _hdr())

def create_resp_ful(ctx):
    """Create while REQUESTING fulfillment, so a fulfillment server returns methods."""
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST",
                 _create_payload(ctx, with_fulfillment=True), _hdr())

def retrieve_resp(ctx):
    """Create, then GET the session back."""
    r = create_resp(ctx)
    cid = (r.json or {}).get("id")
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "GET", None, _hdr())

def nonexistent_resp(ctx):
    """Create referencing a product that cannot exist — MUST be rejected (4xx)."""
    p = _create_payload(ctx)
    p["line_items"][0]["item"]["id"] = "ucp_nonexistent_" + uuid.uuid4().hex[:10]
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", p, _hdr())

def idem_conflict_resp(ctx):
    """Same idempotency-key, DIFFERENT body -> MUST 409 Conflict."""
    k = str(uuid.uuid4())
    fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", _create_payload(ctx), _hdr(k))
    p2 = _create_payload(ctx)
    p2["line_items"][0]["quantity"] = 2
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", p2, _hdr(k))

# ---- data-dependent flows (config-gated) ------------------------------------
def _create_for_complete(ctx):
    """Create a session driven to a completable state, selecting the config option."""
    p = _create_payload(ctx, with_fulfillment=True)
    opt = ctx.config.get("fulfillment_option_id")
    if opt:
        p["fulfillment"]["methods"][0]["groups"][0]["selected_option_id"] = opt
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", p, _hdr())

def complete_resp(ctx):
    """Full happy-path: create -> complete with the merchant's success payment."""
    cid = (_create_for_complete(ctx).json or {}).get("id")
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/complete", "POST",
                 ctx.config.get("complete_payment"), _hdr())

def p_checkout_fields(r):
    """CHK-014: checkout response MUST include ucp, id, line_items, currency, status."""
    if r.status not in (200, 201) or not isinstance(r.json, dict):
        return DEVIATION
    j = r.json
    return CLEAN if all(j.get(k) is not None
                        for k in ("ucp", "id", "line_items", "currency", "status")) else DEVIATION

def update_resp(ctx):
    """CHK-003 / CHK-020@04-08: update a session via PUT -> 200 with a valid checkout.
    Top-level id is REQUIRED on 01-era update requests (CHK-016) but ucp_request:OMIT
    at 2026-04-08 (CHK-035) — send the spec-correct shape for the server's version."""
    c = (create_resp(ctx).json or {})
    cid = c.get("id"); li = (c.get("line_items") or [{}])[0]
    body = {"currency": c.get("currency", "USD"),
            "line_items": [{"id": li.get("id"),
                            "item": {"id": (li.get("item") or {}).get("id")}, "quantity": 3}],
            "payment": {"instruments": (c.get("payment") or {}).get("instruments", [])}}
    if shapes_for(ctx.version).update_carries_id:      # 01-era only; omit at 04-08/08-25
        body["id"] = cid
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "PUT", body, _hdr())

def p_update_ok(r):
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    return CLEAN if r.json.get("id") and r.json.get("status") in STATUS_ENUM else DEVIATION

def p_400(r):
    """Exactly HTTP 400 (a stricter cousin of p_4xx, for requirements that pin 400)."""
    return CLEAN if r.status == 400 else DEVIATION

def chk_missing_id_resp(ctx):
    """CHK-016: top-level `id` is REQUIRED on Update; omitting it (valid path id, line_items
    present) MUST be rejected 4xx and NOT applied."""
    c = (create_resp(ctx).json or {}); cid = c.get("id")
    li = (c.get("line_items") or [{}])[0]
    body = {"currency": c.get("currency", "USD"),  # top-level "id" intentionally OMITTED
            "line_items": [{"id": li.get("id"),
                            "item": {"id": (li.get("item") or {}).get("id")}, "quantity": 1}],
            "payment": {"instruments": (c.get("payment") or {}).get("instruments", [])}}
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "PUT", body, _hdr())

def chk_missing_line_items_resp(ctx):
    """CHK-018: `line_items` is REQUIRED on Create; omitting it MUST be rejected 4xx."""
    p = _create_payload(ctx)
    p.pop("line_items", None)
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", p, _hdr())

def neg_compatible_version_resp(ctx):
    """NEG-015: platform version <= business version MUST be processed (compatible => 2xx)."""
    h = _hdr()
    h["UCP-Agent"] = f'profile="https://spck.dev/agent"; version="{ctx.version}"'
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", _create_payload(ctx), h)

def val_overstock_update_resp(ctx):
    """VAL-002: updating a line-item quantity beyond available stock MUST return 400."""
    c = (create_resp(ctx).json or {}); cid = c.get("id")
    li = (c.get("line_items") or [{}])[0]
    body = {"id": cid, "currency": c.get("currency", "USD"),
            "line_items": [{"id": li.get("id"),
                            "item": {"id": (li.get("item") or {}).get("id")}, "quantity": 10001}],
            "payment": {"instruments": (c.get("payment") or {}).get("instruments", [])}}
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "PUT", body, _hdr())

def disc_empty_clears_resp(ctx):
    """DSC-002: an empty codes array clears previously-applied codes (same session)."""
    c = (create_resp(ctx).json or {})
    cid = c.get("id"); li = (c.get("line_items") or [{}])[0]
    def body(codes):
        return {"id": cid, "currency": c.get("currency", "USD"),
                "line_items": [{"id": li.get("id"),
                                "item": {"id": (li.get("item") or {}).get("id")}, "quantity": 1}],
                "payment": {"instruments": (c.get("payment") or {}).get("instruments", [])},
                "discounts": {"codes": codes}}
    fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "PUT", body([_dvalid(ctx)]), _hdr())
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "PUT", body([]), _hdr())

def p_disc_cleared(r):
    """DSC-004/DSC-002: `codes: []` removes all discount CODES.

    The graded clause is `**Clear codes**: Send empty array "codes": [] to remove all
    discount codes` (shopping/extensions/discount.md L135) — codes, not discounts. An
    AUTOMATIC discount is not a code and the spec says the platform cannot remove it:
    discount.md L189 (`Appear in `discounts.applied` with `automatic: true` and no
    `code` field`), L191 (`Cannot be removed by the platform`) and L140
    (`discounts.applied` contains all active discounts (code-based + automatic)).
    So the graded condition is that no entry carrying a `code` remains, NOT that
    `applied` is empty — requiring empty redded a conformant Business and contradicted
    DSC-013's p_automatic_survives on this same probe
    (normative-basis-adjudication-2026-12-07, FLAG CHECK)."""
    # require a valid checkout body (distinguishes "cleared" from a corrupt/error response)
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    if not (r.json.get("id") and r.json.get("status")):
        return DEVIATION
    d = _discounts(r)
    ap = d.get("applied") if isinstance(d, dict) else None
    if ap is None or ap == []:
        return CLEAN                                # nothing applied at all
    if not isinstance(ap, list):
        return DEVIATION                            # malformed: applied is not a list
    # A survivor must PROVE it is automatic, not merely fail to prove it is coded.
    # Testing only for a `code` member is a bypass: a server can keep the code discount
    # and strip or blank `code` (adversarial review 2026-12-22). discount.md L189 says an
    # automatic entry carries `automatic: true` AND no `code` field, and
    # source/schemas/shopping/discount.json types `automatic` as a boolean with
    # `default: false` at every pin, so an entry that does not SAY automatic:true is not
    # automatic and had to have come from a code.
    def _survivor_ok(e):
        return isinstance(e, dict) and e.get("automatic") is True and not e.get("code")
    return CLEAN if all(_survivor_ok(e) for e in ap) else DEVIATION

def cancel_resp(ctx):
    """Create then cancel -> status MUST be 'canceled'."""
    cid = (create_resp(ctx).json or {}).get("id")
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/cancel", "POST", None, _hdr())

def p_canceled(r):
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    return CLEAN if r.json.get("status") == "canceled" else DEVIATION

def p_fulfil_options(r):
    """FUL-008: each fulfillment option MUST carry id, title, and totals."""
    if r.status not in (200, 201) or not isinstance(r.json, dict):
        return DEVIATION
    try:
        opts = r.json["fulfillment"]["methods"][0]["groups"][0]["options"]
    except (KeyError, IndexError, TypeError):
        return DEVIATION
    if not opts:
        return DEVIATION
    return CLEAN if all(o.get("id") and o.get("title") and ("totals" in o) for o in opts) else DEVIATION

def ful_multi_item_resp(ctx):
    """FUL-026: TWO distinct line items under ONE shipping method with a single group,
    sent with the default platform profile (no config.supports_multi_group=true).
    The business MUST consolidate: every returned method has groups.length == 1.
    (A single-item cart would satisfy the invariant trivially, so the request carries
    two line items — consolidation is actually exercised.)"""
    p = _create_payload(ctx, with_fulfillment=True)
    p["line_items"].append({"id": "li_2", "quantity": 1,
                            "item": {"id": ctx.product_id, "price": 1000}, "totals": []})
    m = p["fulfillment"]["methods"][0]
    m["line_item_ids"] = ["li_1", "li_2"]
    m["groups"][0]["line_item_ids"] = ["li_1", "li_2"]
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", p, _hdr())

def p_single_group_per_method(r):
    """Every fulfillment method carries EXACTLY one group (default supports_multi_group
    is false; zero groups or a split into 2+ groups both violate the MUST)."""
    if r.status not in (200, 201) or not isinstance(r.json, dict):
        return DEVIATION
    f = r.json.get("fulfillment")
    methods = f.get("methods") if isinstance(f, dict) else None
    if not isinstance(methods, list) or not methods:
        return DEVIATION
    for m in methods:
        g = m.get("groups") if isinstance(m, dict) else None
        if not isinstance(g, list) or len(g) != 1:
            return DEVIATION
    return CLEAN

def completed_immutable_resp(ctx):
    """Complete a checkout, then attempt to cancel it -> MUST be rejected (4xx)."""
    cid = (_create_for_complete(ctx).json or {}).get("id")
    fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/complete", "POST",
          ctx.config.get("complete_payment"), _hdr())
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/cancel", "POST", None, _hdr())

def p_rejected_4xx(r):
    return CLEAN if 400 <= r.status < 500 else DEVIATION

def order_get_resp(ctx):
    """Full order-retrieval flow: create -> complete -> GET /orders/{id}."""
    cid = (_create_for_complete(ctx).json or {}).get("id")
    c = fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/complete", "POST",
              ctx.config.get("complete_payment"), _hdr())
    oid = ((c.json or {}).get("order") or {}).get("id")
    return fetch(ctx.shopping_endpoint, f"/orders/{oid}", "GET", None, _hdr())

def p_order_shape(r):
    """ORD-001/002: the order entity MUST include ucp, id, checkout_id, permalink_url."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    j = r.json
    return CLEAN if all(j.get(k) is not None
                        for k in ("ucp", "id", "checkout_id", "permalink_url")) else DEVIATION

def p_order_line_items(r):
    """ORD-004: each order line item MUST include id, item, quantity, totals, and status."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    lis = r.json.get("line_items")
    if not isinstance(lis, list) or not lis:
        return DEVIATION
    for li in lis:
        if not (isinstance(li, dict) and li.get("id") and li.get("item")
                and li.get("quantity") is not None and isinstance(li.get("totals"), list)
                and li.get("status")):
            return DEVIATION
    return CLEAN

def payment_fail_resp(ctx):
    """Complete with the merchant's known-failing payment -> MUST be rejected (402)."""
    cid = (_create_for_complete(ctx).json or {}).get("id")
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/complete", "POST",
                 ctx.config.get("fail_payment"), _hdr())

def out_of_stock_resp(ctx):
    """Create referencing the merchant's known out-of-stock product -> MUST 4xx."""
    p = _create_payload(ctx)
    p["line_items"][0]["item"]["id"] = ctx.config["out_of_stock_id"]
    return fetch(ctx.shopping_endpoint, "/checkout-sessions", "POST", p, _hdr())

def p_error_body(r):
    """VAL-006: a 400 error body MUST be structured with a populated 'detail'."""
    if r.status != 400 or not isinstance(r.json, dict):
        return DEVIATION
    d = r.json.get("detail")
    return CLEAN if isinstance(d, str) and d.strip() else DEVIATION

# ---- discount flows (capability dev.ucp.shopping.discount, config-gated) ------
def _apply_codes(ctx, codes):
    """Create a fresh checkout, then PUT discounts.codes; return the update Resp."""
    c = (create_resp(ctx).json or {})
    cid = c.get("id")
    li = (c.get("line_items") or [{}])[0]
    body = {"id": cid, "currency": c.get("currency", ctx.config.get("currency", "USD")),
            "line_items": [{"id": li.get("id"),
                            "item": {"id": (li.get("item") or {}).get("id")}, "quantity": 1}],
            "payment": {"instruments": (c.get("payment") or {}).get("instruments", [])},
            "discounts": {"codes": codes}}
    return fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}", "PUT", body, _hdr())

def _dvalid(ctx):   return (ctx.config.get("discount") or {}).get("valid_code")
def _dinvalid(ctx): return (ctx.config.get("discount") or {}).get("invalid_code")
def _dsecond(ctx):  return (ctx.config.get("discount") or {}).get("second_valid_code")

def disc_single_resp(ctx):   return _apply_codes(ctx, [_dvalid(ctx)])
def disc_reject_resp(ctx):   return _apply_codes(ctx, [_dvalid(ctx), _dinvalid(ctx)])
def disc_unknown_resp(ctx):  return _apply_codes(ctx, [_dinvalid(ctx)])
def disc_multiple_resp(ctx): return _apply_codes(ctx, [_dvalid(ctx), _dsecond(ctx)])

# ---- catalog flows (capability dev.ucp.shopping.catalog.*, product from config) --
def catalog_search_resp(ctx):
    return fetch(ctx.shopping_endpoint, "/catalog/search", "POST", {"query": "*"}, _hdr())

def catalog_lookup_resp(ctx):
    return fetch(ctx.shopping_endpoint, "/catalog/lookup", "POST",
                 {"ids": [ctx.product_id]}, _hdr())

def p_catalog_search(r):
    """CAT-012: search returns a products array; each product is well-formed (id/title/variants)."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prods = r.json.get("products")
    if not isinstance(prods, list):
        return DEVIATION
    for p in prods:
        if not (isinstance(p, dict) and p.get("id") and p.get("title")
                and isinstance(p.get("variants"), list) and p["variants"]):
            return DEVIATION
    return CLEAN

def catalog_empty_search_resp(ctx):
    return fetch(ctx.shopping_endpoint, "/catalog/search", "POST",
                 {"query": "zzz_no_such_product_zzz"}, _hdr())

def catalog_lookup_variant_resp(ctx):
    return fetch(ctx.shopping_endpoint, "/catalog/lookup", "POST",
                 {"ids": [(ctx.config.get("catalog") or {}).get("variant_id")]}, _hdr())

def p_empty_search(r):
    """CAT-012: a no-match search returns products:[] with no messages (not an error)."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    if r.json.get("products") != []:
        return DEVIATION
    return DEVIATION if r.json.get("messages") else CLEAN

def p_lookup_found(r):
    """CAT-013: lookup by variant id resolves to a product."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prods = r.json.get("products")
    return CLEAN if isinstance(prods, list) and prods else DEVIATION

def _totals(r):
    if r.status not in (200, 201):          # totals are only meaningful on a success response
        return None
    t = (r.json or {}).get("totals") if isinstance(r.json, dict) else None
    return t if isinstance(t, list) else None

def p_totals_subtotal_total(r):
    """TOT-005/006: exactly one totals entry of type subtotal AND exactly one of type total."""
    t = _totals(r)
    if t is None:
        return DEVIATION
    subs = [x for x in t if isinstance(x, dict) and x.get("type") == "subtotal"]
    tots = [x for x in t if isinstance(x, dict) and x.get("type") == "total"]
    return CLEAN if len(subs) == 1 and len(tots) == 1 else DEVIATION

def p_totals_additive_nonneg(r):
    """TOT-015: additive well-known types (subtotal, fulfillment, tax, fee) MUST be >= 0."""
    t = _totals(r)
    if t is None:
        return DEVIATION
    for x in t:
        if isinstance(x, dict) and x.get("type") in ("subtotal", "fulfillment", "tax", "fee"):
            a = x.get("amount")
            if not isinstance(a, (int, float)) or a < 0:
                return DEVIATION
    return CLEAN

# ---- catalog over the MCP transport (JSON-RPC tools/call) — reuses REST predicates,
# since the UCP payload in result.structuredContent is identical across transports. ----
def _mcp_meta():
    return {"ucp-agent": {"profile": "https://spck.dev/agent"}}

def mcp_search_resp(ctx):
    return mcp_call(ctx.mcp_endpoint, "search_catalog",
                    {"meta": _mcp_meta(), "catalog": {"query": "*"}})

def mcp_lookup_resp(ctx):
    return mcp_call(ctx.mcp_endpoint, "lookup_catalog",
                    {"meta": _mcp_meta(), "catalog": {"ids": [ctx.product_id]}})

# --- MCP JSON-RPC 2.0 transport-conformance (checkout-mcp.md / catalog/mcp.md) ---
# These use mcp_call_raw so the predicate can inspect the JSON-RPC ENVELOPE itself
# (jsonrpc / id / result / error) — the "MCP transport MUST implement JSON-RPC 2.0
# and expose UCP OpenRPC operations via tools/call" requirement.
def _mcp_checkout_args(ctx):
    return {"meta": _mcp_meta(),
            "checkout": {"id": str(uuid.uuid4()), "currency": ctx.config.get("currency", "USD"),
                         "line_items": [{"id": "li_1", "quantity": 1,
                                         "item": {"id": ctx.product_id, "price": 1000}, "totals": []}],
                         "payment": {"instruments": [], "handlers": ctx.config.get("payment_handlers", [])},
                         "status": "incomplete", "ucp": {"version": ctx.version},
                         "totals": [], "links": []}}

def mcp_checkout_raw(ctx):
    return mcp_call_raw(ctx.mcp_endpoint, "create_checkout", _mcp_checkout_args(ctx))

def mcp_search_raw(ctx):
    return mcp_call_raw(ctx.mcp_endpoint, "search_catalog",
                        {"meta": _mcp_meta(), "catalog": {"query": "*"}})

def mcp_unknown_raw(ctx):
    # JSON-RPC 2.0 "method not found": an unknown METHOD MUST return a JSON-RPC error
    # object (-32601), never a result. We test the unknown *method* (unambiguously
    # required by JSON-RPC 2.0) rather than an unknown *tool name* under tools/call,
    # which checkout-mcp.md leaves to MCP convention (isError result vs error).
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "rpc.unknown_method_xyz", "params": {}}
    return fetch(ctx.mcp_endpoint, "", "POST", rpc, {"Content-Type": "application/json"})

def mcp_get_product_raw(ctx):
    # MCP-001: the get_product tool exposed via tools/call (catalog Lookup capability).
    return mcp_call_raw(ctx.mcp_endpoint, "get_product",
                        {"meta": _mcp_meta(), "catalog": {"id": ctx.product_id}})

def mcp_get_order_raw(ctx):
    # MCP-005: the get_order tool over MCP. Drive a real order first: create -> complete
    # (REST) -> then fetch it back via get_order over tools/call.
    cid = (_create_for_complete(ctx).json or {}).get("id")
    c = fetch(ctx.shopping_endpoint, f"/checkout-sessions/{cid}/complete", "POST",
              ctx.config.get("complete_payment"), _hdr())
    oid = ((c.json or {}).get("order") or {}).get("id")
    return mcp_call_raw(ctx.mcp_endpoint, "get_order", {"meta": _mcp_meta(), "id": oid})

def p_mcp_result_envelope(r):
    """A successful tools/call MUST return a JSON-RPC 2.0 result envelope:
    {jsonrpc:'2.0', id, result:{structuredContent:{ucp,...}}} and no error."""
    j = r.json
    if r.status != 200 or not isinstance(j, dict):
        return DEVIATION
    if j.get("jsonrpc") != "2.0" or "error" in j:
        return DEVIATION
    sc = (j.get("result") or {}).get("structuredContent")
    return CLEAN if isinstance(sc, dict) and sc.get("ucp") is not None else DEVIATION

def p_mcp_error_envelope(r):
    """An unknown method MUST yield a JSON-RPC 2.0 error object with an integer `code`,
    never a success result. The spec pins the JSON-RPC body, NOT the HTTP status of the
    error (a conformant server may return it under 200 or 4xx), so we assert only the
    body — an error object with an int code and no masquerading result."""
    j = r.json
    if not isinstance(j, dict):
        return DEVIATION
    if j.get("jsonrpc") != "2.0":
        return DEVIATION
    err = j.get("error")
    return CLEAN if isinstance(err, dict) and isinstance(err.get("code"), int) else DEVIATION

# --- A2A transport (checkout-a2a.md): checkout MUST be returned in a DataPart ---
def a2a_checkout_resp(ctx):
    # Structured DataPart request (the spec's structured-input form, e.g. its
    # {action:add_to_checkout,...} example). NOTE: A2A agents interpret input freely —
    # a conformant agent MAY answer a create request with a clarification Message and no
    # checkout yet; this check assumes a fixture/agent that fulfils a create_checkout
    # action directly. The predicate accepts both Message and Task response shapes.
    msg = {"role": "user", "kind": "message", "messageId": "m-" + uuid.uuid4().hex[:12],
           "parts": [{"kind": "data", "data": {"action": "create_checkout"}}]}
    return a2a_call(ctx.a2a_endpoint, msg)

def p_a2a_checkout_datapart(r):
    """A2A-001: the checkout MUST be returned in an A2A Message DataPart keyed
    `a2a.ucp.checkout`. A conformant agent MAY wrap the Message in a Task
    (checkout-a2a.md L115-119), so we search the whole result subtree for the DataPart
    rather than assuming a bare-Message `result.parts` shape (which would false-fail a
    Task response)."""
    j = r.json
    if r.status != 200 or not isinstance(j, dict) or j.get("jsonrpc") != "2.0":
        return DEVIATION
    hit = []
    def walk(o):
        if hit:
            return
        if isinstance(o, dict):
            data = o.get("data")
            co = data.get("a2a.ucp.checkout") if isinstance(data, dict) else None
            if isinstance(co, dict) and co.get("ucp") is not None:
                hit.append(True); return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(j.get("result"))
    return CLEAN if hit else DEVIATION

def p_catalog_lookup_inputs(r):
    """CAT-017/018: lookup variants MUST carry a non-empty inputs correlation array."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prods = r.json.get("products")
    if not isinstance(prods, list) or not prods:
        return DEVIATION
    for p in prods:
        for v in (p.get("variants") or []):
            inp = v.get("inputs")
            if not isinstance(inp, list) or not inp or not all(i.get("id") for i in inp):
                return DEVIATION
    return CLEAN

def catalog_searchless_resp(ctx):
    """A search request with NO recognized input (no query, no filters) — invalid per
    search.md regardless of the merchant's own input rules."""
    return fetch(ctx.shopping_endpoint, "/catalog/search", "POST", {}, _hdr())

def p_search_input_required(r):
    """CAT-009/010: an input-less search request must not be graded as valid. search.md
    MUSTs the validation; rest.md's two-layer model places request-validation failures
    at the transport layer (400 = missing required parameters), so CLEAN = 4xx with a
    structured error body. A 200 (with or without products) means the merchant treated
    an invalid request as a valid browse — validation demonstrably didn't happen."""
    if not (400 <= r.status < 500):
        return DEVIATION
    j = r.json
    if not isinstance(j, dict):
        return DEVIATION
    return CLEAN if (j.get("detail") or j.get("messages") or j.get("error")
                     or j.get("error_code")) else DEVIATION

def catalog_lookup_dup_resp(ctx):
    """Batch lookup with a GUARANTEED duplicate: [product, product, variant] — at most
    2 distinct products can resolve (1 when the variant belongs to the product)."""
    vid = (ctx.config.get("catalog") or {}).get("variant_id")
    return fetch(ctx.shopping_endpoint, "/catalog/lookup", "POST",
                 {"ids": [ctx.product_id, ctx.product_id, vid]}, _hdr())

def p_lookup_dedup(r):
    """CAT-015/016: duplicate identifiers are deduplicated; identifiers resolving to
    the same product return it once. We sent 3 identifiers with a duplicate, so the
    response must carry UNIQUE product ids and fewer products than identifiers."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prods = r.json.get("products")
    if not isinstance(prods, list) or not prods:
        return DEVIATION
    ids = [p.get("id") for p in prods if isinstance(p, dict)]
    if len(ids) != len(prods) or len(ids) != len(set(ids)):
        return DEVIATION                    # same product returned twice (CAT-016)
    return CLEAN if len(prods) < 3 else DEVIATION   # duplicate id collapsed (CAT-015)

def catalog_lookup_unknown_resp(ctx):
    """Batch lookup mixing a known product id with an id that cannot exist."""
    return fetch(ctx.shopping_endpoint, "/catalog/lookup", "POST",
                 {"ids": [ctx.product_id, "ucp_nonexistent_" + uuid.uuid4().hex[:10]]},
                 _hdr())

def p_lookup_partial(r):
    """CAT-025/020: lookup stays HTTP 200 with the UCP envelope when some identifiers
    are unknown (application outcome, not a transport error); the known id still
    resolves; the unknown one yields fewer products than identifiers requested."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    if not isinstance(r.json.get("ucp"), dict):
        return DEVIATION                    # CAT-020: the UCP envelope must be there
    prods = r.json.get("products")
    if not isinstance(prods, list) or not prods:
        return DEVIATION                    # the known id must still resolve
    return CLEAN if len(prods) < 2 else DEVIATION

def catalog_lookup_toolarge_resp(ctx):
    """A lookup batch of max_batch+1 identifiers (merchant's cap from config)."""
    cap = int((ctx.config.get("catalog") or {}).get("max_batch") or 0)
    ids = [ctx.product_id] + [f"ucp_batch_probe_{i}" for i in range(cap)]
    return fetch(ctx.shopping_endpoint, "/catalog/lookup", "POST", {"ids": ids}, _hdr())

def p_request_too_large(r):
    """CAT-026/027: a batch exceeding the merchant's limit MUST be rejected with
    HTTP 400 and a `request_too_large` error (rest.md conformance item 5)."""
    if r.status != 400 or not isinstance(r.json, dict):
        return DEVIATION
    j = r.json
    codes = {m.get("code") for m in j.get("messages", []) if isinstance(m, dict)}
    if "request_too_large" in codes or j.get("code") == "request_too_large" \
       or (isinstance(j.get("error"), dict) and j["error"].get("code") == "request_too_large"):
        return CLEAN
    return DEVIATION

# ---- get_product (/catalog/product) + pagination flows -----------------------
def _gp(ctx, body):
    return fetch(ctx.shopping_endpoint, "/catalog/product", "POST", body, _hdr())

def catalog_endpoints_resp(ctx):
    """CAT-022/023: probe every advertised catalog capability's REST endpoint(s);
    return the first failing response, else the final /catalog/product response
    (Lookup advertised => BOTH /catalog/lookup and /catalog/product available)."""
    if "dev.ucp.shopping.catalog.search" in ctx.capabilities:
        r = fetch(ctx.shopping_endpoint, "/catalog/search", "POST",
                  {"query": "*"}, _hdr())
        if r.status != 200:
            return r
    r = fetch(ctx.shopping_endpoint, "/catalog/lookup", "POST",
              {"ids": [ctx.product_id]}, _hdr())
    if r.status != 200:
        return r
    return _gp(ctx, {"id": ctx.product_id})

def p_getproduct_ok(r):
    """A live /catalog/product endpoint: HTTP 200 with a singular product object."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prod = r.json.get("product")
    return CLEAN if isinstance(prod, dict) and prod.get("id") else DEVIATION

def catalog_getproduct_ids_resp(ctx):
    """CAT-014: get_product must support BOTH id kinds — probe by product id, then
    return the by-variant-id response (either failing fails the predicate)."""
    r = _gp(ctx, {"id": ctx.product_id})
    if r.status != 200 or not isinstance(r.json, dict) or not r.json.get("product"):
        return r
    vid = (ctx.config.get("catalog") or {}).get("variant_id")
    return _gp(ctx, {"id": vid})

def catalog_getproduct_variant_resp(ctx):
    vid = (ctx.config.get("catalog") or {}).get("variant_id")
    return _gp(ctx, {"id": vid})

def p_getproduct_variant_first(r, ctx):
    """CAT-032: for a variant-id get_product, the requested variant MUST be the
    first (featured) element of product.variants."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    variants = (r.json.get("product") or {}).get("variants")
    if not isinstance(variants, list) or not variants:
        return DEVIATION
    want = (ctx.config.get("catalog") or {}).get("variant_id")
    return CLEAN if variants[0].get("id") == want else DEVIATION

def catalog_getproduct_notfound_resp(ctx):
    return _gp(ctx, {"id": "ucp_nonexistent_" + uuid.uuid4().hex[:10]})

def p_getproduct_not_found(r):
    """CAT-019/020: unknown get_product id is an APPLICATION outcome — HTTP 200 with
    ucp.status=error and a descriptive message, not a transport error."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    if (r.json.get("ucp") or {}).get("status") != "error":
        return DEVIATION
    msgs = r.json.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return DEVIATION
    return CLEAN if any(isinstance(m, dict) and m.get("content") for m in msgs) \
        else DEVIATION

def catalog_getproduct_configurable_resp(ctx):
    pid = (ctx.config.get("catalog") or {}).get("configurable_product_id")
    return _gp(ctx, {"id": pid})

def p_getproduct_selected(r):
    """CAT-033: a configurable product's get_product response MUST include
    product.selected (effective selections — featured defaults here)."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prod = r.json.get("product")
    if not isinstance(prod, dict) or not prod.get("options"):
        return DEVIATION                    # config promised configurable options
    sel = prod.get("selected")
    if not isinstance(sel, list) or not sel:
        return DEVIATION
    return CLEAN if all(isinstance(s, dict) and s.get("name") and s.get("label")
                        for s in sel) else DEVIATION

def catalog_paginated_search_resp(ctx):
    q = (ctx.config.get("catalog") or {}).get("paginated_query")
    return fetch(ctx.shopping_endpoint, "/catalog/search", "POST", {"query": q}, _hdr())

def p_pagination_default_limit(r, ctx):
    """CAT-024 (page 1): with NO limit requested and >10 known matches (config),
    the default page size of 10 applies (never more; MAY clamp lower per search.md),
    has_next_page is true and a continuation cursor is present."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    prods, pag = r.json.get("products"), r.json.get("pagination")
    if not isinstance(prods, list) or not prods or len(prods) > 10:
        return DEVIATION
    if not isinstance(pag, dict) or pag.get("has_next_page") is not True:
        return DEVIATION
    cur = pag.get("cursor")
    return CLEAN if isinstance(cur, str) and cur else DEVIATION

def catalog_cursor_walk_resp(ctx):
    """Follow page 1's cursor; return page 2 (or page 1 if it offered no cursor,
    which the predicate will fail)."""
    r1 = catalog_paginated_search_resp(ctx)
    cur = ((r1.json or {}).get("pagination") or {}).get("cursor") \
        if isinstance(r1.json, dict) else None
    if r1.status != 200 or not cur:
        return r1
    q = (ctx.config.get("catalog") or {}).get("paginated_query")
    return fetch(ctx.shopping_endpoint, "/catalog/search", "POST",
                 {"query": q, "cursor": cur}, _hdr())

def p_pagination_cursor_walk(r, ctx):
    """CAT-024 (page 2): the cursor resumes the stream — with config-known total,
    page 2 carries exactly total-10 products and closes when the stream is done."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    total = int((ctx.config.get("catalog") or {}).get("paginated_total") or 0)
    prods, pag = r.json.get("products"), r.json.get("pagination")
    if not isinstance(prods, list) or not isinstance(pag, dict):
        return DEVIATION
    want = min(10, total - 10)
    if len(prods) != want:
        return DEVIATION
    return CLEAN if pag.get("has_next_page") is (total > 20) else DEVIATION

# ---- cart flows (capability dev.ucp.shopping.cart, product from config) -------
def cart_create_resp(ctx):
    return fetch(ctx.shopping_endpoint, "/carts", "POST",
                 {"line_items": [{"item": {"id": ctx.product_id}, "quantity": 2}],
                  "currency": ctx.config.get("currency", "USD")}, _hdr())

def p_cart_shape(r):
    """CART-029: a cart response MUST include ucp, id, line_items, currency, totals."""
    if r.status not in (200, 201) or not isinstance(r.json, dict):
        return DEVIATION
    j = r.json
    if not (j.get("ucp") and j.get("id") and j.get("currency")
            and isinstance(j.get("line_items"), list) and isinstance(j.get("totals"), list)):
        return DEVIATION
    return CLEAN

def p_cart_line_items(r):
    """CART-031: each cart line item MUST include id, item, quantity, and totals."""
    if r.status not in (200, 201) or not isinstance(r.json, dict):
        return DEVIATION
    lis = r.json.get("line_items")
    if not isinstance(lis, list) or not lis:
        return DEVIATION
    for li in lis:
        if not (isinstance(li, dict) and li.get("id") and isinstance(li.get("item"), dict)
                and li.get("quantity") is not None and isinstance(li.get("totals"), list)):
            return DEVIATION
    return CLEAN

def _discounts(r):  return (r.json or {}).get("discounts") if isinstance(r.json, dict) else None
def _applied(r):
    d = _discounts(r); return d.get("applied") if isinstance(d, dict) else None
def _has_discount_total(r):
    tot = (r.json or {}).get("totals") if isinstance(r.json, dict) else None
    return isinstance(tot, list) and any(
        isinstance(t, dict) and t.get("type") in ("discount", "items_discount") for t in tot)

# ---- predicates -------------------------------------------------------------
def p_version(r):
    import re
    v = (r.json or {}).get("version")
    return CLEAN if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else DEVIATION

def p_rest_endpoint(r, ctx):
    svc = ((r.json or {}).get("services") or {}).get("dev.ucp.shopping") or []
    if ctx.version == "2026-01-11":
        # 2026-01-11 service OBJECT (service_schema.json): the rest binding is the
        # `rest` member carrying the endpoint, not a transport-list entry
        rest = svc.get("rest") if isinstance(svc, dict) else None
        return CLEAN if isinstance(rest, dict) and rest.get("endpoint") else DEVIATION
    rest = next((s for s in svc if isinstance(s, dict) and s.get("transport") == "rest"), None)
    return CLEAN if rest and rest.get("endpoint") else DEVIATION

def p_profile_schema(r, ctx):
    """DISC-000: the discovered profile MUST validate against the official ucp.json
    business_schema (via the ucp-schema oracle). Catches ALL profile-structure
    deviations (capabilities/services shape, required fields) in one spec-anchored
    check. Returns INCONCLUSIVE if the oracle isn't available (caller -> not-tested)."""
    import pathlib as _pl
    sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "selfcheck"))
    try:
        from schema_oracle import validate_profile, OracleUnavailable
    except Exception:
        return INCONCLUSIVE
    try:
        ok, _ = validate_profile(r.json, version=ctx.version or "2026-01-23", role="business")
    except Exception:
        # OracleUnavailable OR any oracle-wiring glitch -> inconclusive, NEVER a false
        # deviation. Only a clean "oracle ran and rejected" yields a deviation.
        return INCONCLUSIVE
    return CLEAN if ok else DEVIATION

def p_reverse_domain(r, ctx):
    caps = (r.json or {}).get("capabilities")
    import re
    if ctx.version == "2026-01-11":
        # 2026-01-11 declares capabilities as an ARRAY of entries whose reverse-domain
        # name lives in each entry's `name` (capability.json $defs/discovery); any
        # other shape (incl. the newer keyed object) is non-conformant THERE.
        if not isinstance(caps, list) or not caps:
            return DEVIATION
        names = [e.get("name") for e in caps if isinstance(e, dict)]
        return CLEAN if names and all(
            isinstance(n, str) and re.match(r"^[a-z0-9.]+\.[a-z0-9_]+", n)
            for n in names) else DEVIATION
    # DISC-001: capabilities MUST be a keyed object whose names are reverse-domain form.
    # A list/array (or missing) is non-conformant -> deviation (never iterate it blindly).
    if not isinstance(caps, dict) or not caps:
        return DEVIATION
    return CLEAN if all(re.match(r"^[a-z0-9.]+\.[a-z0-9_]+", k) for k in caps) else DEVIATION

def p_create_ok(r):
    if r.status not in (200, 201) or not isinstance(r.json, dict):
        return DEVIATION
    return CLEAN if r.json.get("id") and r.json.get("status") in STATUS_ENUM else DEVIATION

def p_fulfillment_shape(r):
    try:
        m = r.json["fulfillment"]["methods"][0]
    except (KeyError, IndexError, TypeError):
        return DEVIATION
    return CLEAN if m.get("id") and m.get("type") in ("shipping", "pickup") else DEVIATION

def p_get_ok(r):
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    return CLEAN if r.json.get("id") and r.json.get("status") in STATUS_ENUM else DEVIATION

def p_4xx(r):
    return CLEAN if 400 <= r.status < 500 else DEVIATION

def p_409(r):
    return CLEAN if r.status == 409 else DEVIATION

def p_completed(r, ctx=None):
    """CHK-025 via wire_shapes.completion_ok: completed+order at every version; the
    complete_in_progress/no-order (async accepted) branch only at 2026-08-25. Without
    a ctx (legacy single-arg callers) the strict synchronous rule applies."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    if ctx is None:
        return CLEAN if r.json.get("status") == "completed" and r.json.get("order") else DEVIATION
    return CLEAN if shapes_for(ctx.version).completion_ok(r.json) else DEVIATION

def p_complete_binding(r, ctx=None):
    """CHK-021 at 2026-04-08 and 2026-08-25 ONLY (its own verdict via
    MCheck.id_predicates): the BINDING, that Complete Checkout is SERVED at this verb and
    path and answers with a checkout object. That is what the row states -- "Complete
    Checkout places the order via POST /checkout-sessions/{id}/complete" -- and it is
    satisfied by ANY of the statuses the pin permits, including the `incomplete` that
    shopping/checkout/index.md L435-L437 MANDATES when an Action prevents acceptance.
    Grading this id on the COMPLETION shape instead redded a conformant Business; see
    per_id_verdicts.

    `status` is a required member of the checkout object (source/schemas/shopping/
    checkout.json L8-L16), so requiring it is not an extra condition. This is exactly what
    the 2 mutants `kills` attributes to CHK-021 prove: `status:500` (not served) and
    `drop:status` (no checkout object). It deliberately asserts NOTHING about the
    completion outcome, which is CHK-025."""
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    st = r.json.get("status")
    return CLEAN if isinstance(st, str) and st else DEVIATION

def p_402(r):
    return CLEAN if r.status == 402 else DEVIATION

def _cred_tokens(payment):
    """All raw credential token strings inside a payment body (to check they aren't echoed)."""
    toks = []
    for inst in ((payment or {}).get("payment", {}) or {}).get("instruments", []) or []:
        t = (inst.get("credential") or {}).get("token")
        if isinstance(t, str) and t:
            toks.append(t)
    return toks

def p_no_echo(r, ctx):
    """PAY-009: a successful completion MUST NOT echo the raw payment credential back."""
    if not isinstance(r.json, dict) or r.json.get("status") != "completed":
        return DEVIATION
    body = json.dumps(r.json)
    toks = _cred_tokens(ctx.config.get("complete_payment"))
    return DEVIATION if any(t in body for t in toks) else CLEAN

def p_disc_single(r, ctx):
    """DSC-004/011: the valid code is applied (code + amount>0) and surfaced as a total."""
    if r.status != 200:
        return DEVIATION
    ap = _applied(r)
    if not isinstance(ap, list) or not ap:
        return DEVIATION
    first = ap[0]
    if not (isinstance(first, dict) and first.get("code") == _dvalid(ctx)
            and isinstance(first.get("amount"), int) and first["amount"] > 0):
        return DEVIATION
    return CLEAN if _has_discount_total(r) else DEVIATION

def p_disc_applied_fields(r, ctx):
    """DSC-012: an applied_discount MUST include title and a non-negative integer amount."""
    if r.status != 200:
        return DEVIATION
    ap = _applied(r)
    if not isinstance(ap, list) or not ap:
        return DEVIATION
    for d in ap:
        if not (isinstance(d, dict) and isinstance(d.get("title"), str) and d["title"]
                and isinstance(d.get("amount"), int) and d["amount"] >= 0):
            return DEVIATION
    return CLEAN

def p_disc_multiple(r, ctx):
    """DSC-006@04-08+ / DSC-005@01-era: two valid codes submitted together are either BOTH
    applied, or the one not applied is REJECTED IN THE OPEN.

    Accept-both on its own is not a requirement (AMB-015, owner decision 52): the quote
    behind these rows says `discounts.applied` contains all ACTIVE discounts, which is
    about what a response reports and not about what a business must accept, and
    discount.md defines `discount_code_combination_disallowed` for exactly the opposite
    outcome. So a business that applies one code and refuses the other with that code
    conforms, and a check that demands both deviates on a conformant server.

    What IS graded, and what this predicate holds to: every code the business did apply
    appears in `applied` (the rowed clause), and a code it did NOT apply is accounted for
    by a message, so silently swallowing the second code is still a deviation."""
    if r.status != 200:
        return DEVIATION
    ap = _applied(r)
    if not isinstance(ap, list):
        return DEVIATION
    applied = {d.get("code") for d in ap if isinstance(d, dict)}
    first, second = _dvalid(ctx), _dsecond(ctx)
    if first not in applied:
        return DEVIATION                 # the single-code case already works; this is a regression
    if second in applied:
        return CLEAN                     # both applied: the accept-both outcome, still conformant
    msgs = (r.json or {}).get("messages")
    if not isinstance(msgs, list):
        return DEVIATION                 # second code neither applied nor accounted for
    return CLEAN if any(isinstance(m, dict) and second in (m.get("content") or "")
                        for m in msgs) else DEVIATION

def p_disc_reject_one(r, ctx):
    """DSC-007@01-era / DSC-030@04-08+: accept-one-reject-one — the valid code is applied
    and the rejected code is NOT applied. The echo of the rejected code in discounts.codes
    is NOT graded: it rests on example narrative alone (discount.md "Rejected discount
    code"), discount.json types `codes` as optional input, and the register ruling on
    DSC-007 (normative-basis-adjudication-2026-11-18, owner sample 2026-12-04) says no
    test may assert it. A response without discounts.codes is conformant."""
    if r.status != 200:
        return DEVIATION
    d = _discounts(r)
    if not isinstance(d, dict):
        return DEVIATION
    ap = d.get("applied")
    if not isinstance(ap, list):
        return DEVIATION
    applied_codes = {x.get("code") for x in ap if isinstance(x, dict)}
    if _dvalid(ctx) not in applied_codes:        return DEVIATION   # valid one applied
    if _dinvalid(ctx) in applied_codes:          return DEVIATION   # rejected NOT applied
    return CLEAN

def p_disc_rejected_msg(r, ctx):
    """DSC-006@01-era / DSC-007@04-08: a rejected code is COMMUNICATED via messages[]
    (discount.md 'Rejected discount code': warning naming the offending code) and is
    absent from applied[]. The echo in discounts.codes is NOT graded (see
    p_disc_reject_one). Config-gated: the official Flower Shop golden does NOT emit
    these messages, so it skips there (same pattern as case-insensitive codes) and
    gates on the controlled fixtures."""
    if r.status != 200:
        return DEVIATION
    d = _discounts(r)
    # `discounts` may be ABSENT from a conformant response, so only what is present is
    # inspected; present and not an object is a deviation, not a free pass
    if d is not None and not isinstance(d, dict):
        return DEVIATION
    if isinstance(d, dict) and any(isinstance(a, dict) and a.get("code") == _dinvalid(ctx)
                                   for a in d.get("applied") or []):
        return DEVIATION
    msgs = (r.json or {}).get("messages")
    if not isinstance(msgs, list) or not msgs:
        return DEVIATION
    return CLEAN if any(_dinvalid(ctx) in (m.get("content") or "") for m in msgs
                        if isinstance(m, dict)) else DEVIATION

def p_disc_unknown(r, ctx):
    """DSC-007@01-era (the graded clause): an unknown-only code is rejected — nothing
    applied, no discount total. The echo in discounts.codes is NOT graded (see
    p_disc_reject_one), and with nothing applied a conformant response may carry no
    `discounts` member at all, so its presence is not graded either."""
    # a real checkout body (distinguishes "nothing applied" from a corrupt/error response)
    if r.status != 200 or not isinstance(r.json, dict):
        return DEVIATION
    if not (r.json.get("id") and r.json.get("status")):
        return DEVIATION
    d = _discounts(r)
    if d is not None and not isinstance(d, dict):
        return DEVIATION                               # present and not the typed object
    if isinstance(d, dict) and d.get("applied"):
        return DEVIATION                               # bogus code wrongly applied
    return DEVIATION if _has_discount_total(r) else CLEAN

# ---- the merchant-agnostic check set (2026-01-23 / 2026-04-08 shared core) ---
CHECKS = [
    # DISC-013 is a 2026-01-11/01-23 register row only ("profile MUST return 200 OK
    # with the expected version..."). The 2026-04-08 register dropped the id, but
    # the duty survives schema-anchored: ucp.json@a2d8bf0b $defs.base requires
    # `version`, graded normatively by discovery.profile_schema (DISC-000). Keep
    # the probe running at 04-08 as a soundness anchor (still must clean-pass +
    # kill on 04-08 goldens) while attributing nothing there (04-08 scoping pass,
    # 2026-08-04).
    MCheck("discovery.version", ["DISC-013"], "MUST", profile_resp, p_version,
           ["drop:version", "corrupt-json", "empty"],
           req_ids_map={"2026-04-08": [], "2026-08-25": []}),
    # DISC-007@01-era ("A service endpoint MUST be a valid URL with scheme (https)")
    # is textually the SAME rule the 2026-04-08 register renumbers to DISC-005
    # ("service endpoint MUST be a valid HTTPS URL", overview.md#L147). transport=
    # "rest" already scopes this to servers that DECLARE a REST binding, so at
    # 04-08 it grades DISC-005 as applied to the declared rest endpoint — it can
    # never demand a REST transport of an MCP-only merchant (04-08 scoping pass,
    # 2026-08-04).
    MCheck("discovery.rest_endpoint", ["DISC-007"], "MUST", profile_resp, p_rest_endpoint,
           ["drop:services", "set:services={}", "corrupt-json"], transport="rest",
           req_ids_map={"2026-04-08": ["DISC-005"], "2026-08-25": ["DISC-005"]}, versions=V_0825),
    MCheck("discovery.reverse_domain_names", ["DISC-001"], "MUST", profile_resp, p_reverse_domain,
           ["drop:capabilities", "set:capabilities={}", "corrupt-json"],
           req_ids_map={"2026-04-08": [], "2026-08-25": []}),
    # versions: DISC-000 is not a register row at 2026-01-11, and this check's
    # mutation set targets the keyed-object profile generation (capabilities=[] is
    # VALID at 01-11, where the array form is canonical). The 01-11 profile-schema
    # anchor is discovery.capability_spec_schema_01_11 (merchant_checks_01_11_01_23.py),
    # which oracle-validates the discovery_profile def.
    MCheck("discovery.profile_schema", ["DISC-000"], "MUST", profile_resp, p_profile_schema,
           ["drop:version", "set:capabilities=[]", "set:services=[]", "corrupt-json"],
           versions=("2026-01-23", "2026-04-08")),
    MCheck("checkout.create_valid", ["CHK-001"], "MUST", create_resp, p_create_ok,
           ["status:500", "drop:id", "set:status=\"bogus\"", "empty"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-018"], "2026-08-25": ["CHK-018"]}, versions=V_0825),
    MCheck("checkout.retrieve", ["CHK-002"], "MUST", retrieve_resp, p_get_ok,
           ["status:404", "drop:id", "drop:status", "empty", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-019"], "2026-08-25": ["CHK-019"]}, versions=V_0825),
    MCheck("checkout.response_fields", ["CHK-014"], "MUST", create_resp, p_checkout_fields,
           ["status:500", "drop:ucp", "drop:line_items", "drop:currency", "empty", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-034"], "2026-08-25": ["CHK-034"]}, versions=V_0825),
    MCheck("checkout.update", ["CHK-003"], "MUST", update_resp, p_update_ok,
           ["status:500", "drop:id", "drop:status", "empty", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-020"], "2026-08-25": ["CHK-020"]}, versions=V_0825),
    MCheck("checkout.update_requires_id", ["CHK-016"], "MUST", chk_missing_id_resp, p_4xx,
           ["status:200", "status:201", "status:204"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           versions=("2026-01-11", "2026-01-23")),
    MCheck("checkout.create_requires_line_items", ["CHK-018"], "MUST", chk_missing_line_items_resp, p_4xx,
           ["status:200", "status:201"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-038"], "2026-08-25": ["CHK-038"]}, versions=V_0825),
    # NEG-015 ("platform version <= business version MUST be processed") is a
    # 2026-01-11/01-23 register row; the 2026-04-08 negotiation rows (NEG-001..005)
    # register only the ERROR mappings — the positive case has no 04-08 id. The
    # probe is a plain valid create carrying an explicit compatible version, so it
    # cannot false-flag a conformant 04-08 server (refusing it would violate
    # CHK-018 anyway): keep it running everywhere as a live anchor, attribute
    # nothing at 04-08 (04-08 scoping pass, 2026-08-04).
    MCheck("negotiation.compatible_version_processed", ["NEG-015"], "MUST", neg_compatible_version_resp, p_create_ok,
           ["status:400", "status:500", "drop:id", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": [], "2026-08-25": []}),
    # VAL-001/002/003/004 are 2026-01-11/01-23 rows pinning EXACT HTTP statuses
    # (overview.md#L1032-L1033: 400 for stock/product validation, 402 for a failing
    # payment token). The 2026-04-08 register carries NO equivalent MUSTs: it
    # replaced status-pinned validation with the messages[] error envelope
    # (ERR-028/029/030, covered by the 04-08 ERR checks) plus MAY-level error
    # codes (ERR-008: out_of_stock, payment_failed, ... are EXAMPLE values), and
    # some 04-08 outcomes legitimately map to HTTP 200-with-error-envelope
    # (NEG-002, CAT-019/020). Running these against a 04-08 server would assert a
    # status the spec no longer pins — a false-deviation generator against a
    # conformant merchant — so they are version-locked, not mapped
    # (04-08 scoping pass, 2026-08-04; cf. validation.error_body/VAL-006 precedent).
    MCheck("validation.overstock_update_400", ["VAL-002"], "MUST", val_overstock_update_resp, p_400,
           ["status:200", "status:201", "status:409", "status:500", "status:402"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           versions=("2026-01-11", "2026-01-23")),
    MCheck("validation.nonexistent_product", ["VAL-003"], "MUST", nonexistent_resp, p_4xx,
           ["status:200", "status:201"],
           capability="dev.ucp.shopping.checkout", transport="rest",
           versions=("2026-01-11", "2026-01-23")),
    # IDM-004@01-era ("MUST return 409 Conflict if the key is reused with different
    # parameters", checkout-rest.md#L1219) is the SAME rule the 2026-04-08 register
    # renumbers into CHK-048 ("...return 409 if reused with different parameters",
    # checkout-rest.md#L1242) — verbatim-equal conflict clause, so the check runs
    # at every version and attributes the renumbered id at 04-08. The 04-08
    # receiver tier's checkout.idempotency_conflict grades the same row against
    # the controlled fixture; this adds the merchant-agnostic contributor
    # (04-08 scoping pass, 2026-08-04).
    MCheck("idempotency.conflict_409", ["IDM-004"], "MUST", idem_conflict_resp, p_409,
           ["status:200", "status:201"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-048"], "2026-08-25": ["CHK-048"]}, versions=V_0825),
    MCheck("fulfillment.method_shape", ["FUL-003"], "MUST", create_resp_ful, p_fulfillment_shape,
           ["drop:fulfillment", "drop:fulfillment.methods.0.type", "corrupt-json"],
           capability="dev.ucp.shopping.fulfillment", needs=("product",), transport="rest", versions=V_0825),
    MCheck("fulfillment.option_shape", ["FUL-008"], "MUST", create_resp_ful, p_fulfil_options,
           ["status:500", "drop:fulfillment",
            "drop:fulfillment.methods.0.groups.0.options.0.title", "corrupt-json"],
           capability="dev.ucp.shopping.fulfillment", needs=("product",), transport="rest", versions=V_0825),
    MCheck("fulfillment.single_group_default", ["FUL-026"], "MUST", ful_multi_item_resp,
           p_single_group_per_method,
           ["status:500", "empty", "corrupt-json",
            'set:fulfillment={"methods":[{"id":"m1","type":"shipping",'
            '"line_item_ids":["li_1","li_2"],'
            '"destinations":$DESTS,'
            '"selected_destination_id":"d1",'
            '"groups":[{"id":"g1","line_item_ids":["li_1"],"selected_option_id":"std"},'
            '{"id":"g2","line_item_ids":["li_2"],"selected_option_id":"std"}]}]}',
            "drop:fulfillment.methods.0.groups"],
           capability="dev.ucp.shopping.fulfillment", needs=("product",), transport="rest", versions=V_0825),
    MCheck("checkout.cancel", ["CHK-005"], "MUST", cancel_resp, p_canceled,
           ["status:500", "set:status=\"incomplete\"", "drop:status", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", needs=("product",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-022"], "2026-08-25": ["CHK-022"]}, versions=V_0825),
    # --- data-dependent (config-gated) — merchant supplies the concrete inputs ---
    MCheck("checkout.complete_order", ["CHK-004", "CHK-008"], "MUST", complete_resp, p_completed,
           ["status:500", "set:status=\"incomplete\"", "drop:order", "drop:status"],
           capability="dev.ucp.shopping.order", needs=("product",),
           cfg_needs=("complete_payment",), transport="rest",
           req_ids_map={"2026-04-08": ["CHK-021", "CHK-025"], "2026-08-25": ["CHK-021", "CHK-025"]}, versions=V_0825,
           kills={"CHK-021": ["status:500", "drop:status"],            # the POST places the order
                  "CHK-025": ['set:status="incomplete"', "drop:order"]},
           # CHK-021 grades the BINDING and gets its own verdict, so it no longer inherits
           # CHK-025's deviation on a response the pin permits or mandates. CHK-025 is
           # deliberately absent: its requirement carries an async branch outside its quote
           # and is HELD for a rewrite, so its strictness is a separate, owner-level matter.
           id_predicates={"CHK-021": p_complete_binding}),
    MCheck("payment.no_credential_echo", ["PAY-009"], "MUST NOT", complete_resp, p_no_echo,
           ["set:order.leak=$CRED", "set:status=\"incomplete\"", "drop:status"],
           needs=("product",), cfg_needs=("complete_payment",), transport="rest",
           req_ids_map={"2026-04-08": ["PAY-011"], "2026-08-25": ["PAY-011"]}, versions=V_0825),
    MCheck("checkout.completed_immutable", ["CHK-012"], "MUST", completed_immutable_resp,
           p_rejected_4xx, ["status:200", "status:201"],
           capability="dev.ucp.shopping.order", needs=("product",),
           cfg_needs=("complete_payment",), transport="rest", versions=V_0825,   # CHK-017 basis ruled `definition` (normative-basis-adjudication-2026-11-24, relabelled from `bullet`); attributed at 08-25 at W1 integration
           req_ids_map={"2026-04-08": ["CHK-017"], "2026-08-25": ["CHK-017"]}),
    MCheck("order.entity_shape", ["ORD-001", "ORD-002"], "MUST", order_get_resp, p_order_shape,
           ["status:404", "drop:ucp", "drop:checkout_id", "drop:permalink_url", "corrupt-json"],
           capability="dev.ucp.shopping.order", needs=("product",),
           cfg_needs=("complete_payment",), transport="rest",
           req_ids_map={"2026-04-08": ["ORD-001"], "2026-08-25": ["ORD-001"]}, versions=V_0825),
    MCheck("order.line_item_shape", ["ORD-004"], "MUST", order_get_resp, p_order_line_items,
           ["status:404", "set:line_items=[]", "drop:line_items.0.status",
            "drop:line_items.0.totals", "corrupt-json"],
           capability="dev.ucp.shopping.order", needs=("product",),
           cfg_needs=("complete_payment",), transport="rest",
           req_ids_map={"2026-04-08": ["ORD-005"], "2026-08-25": ["ORD-005"]}, versions=V_0825),
    # VAL-004/VAL-001: version-locked to the 01-era registers that pin their HTTP
    # statuses — see the VAL-002/003 comment above for the full 04-08 grounding.
    MCheck("validation.payment_failure", ["VAL-004"], "MUST", payment_fail_resp, p_402,
           ["status:200", "status:201"], needs=("product",),
           cfg_needs=("fail_payment",), transport="rest",
           versions=("2026-01-11", "2026-01-23")),
    # VAL-001's 4xx-on-out-of-stock reading is a 01-era contract. The 2026-04-08
    # two-layer model makes unavailable merchandise a BUSINESS OUTCOME — HTTP 200
    # with the envelope and messages (checkout-rest.md Error Responses; CHK-051/
    # CHK-053) — graded by checkout.unavailable_* in merchant_checks_04_08_receiver.
    # Version-scoped so a conformant 04-08 server is never false-flagged (the same
    # split validation.error_body below already applies for VAL-006).
    MCheck("validation.out_of_stock", ["VAL-001"], "MUST", out_of_stock_resp, p_4xx,
           ["status:200", "status:201"], cfg_needs=("out_of_stock_id",),
           versions=("2026-01-11", "2026-01-23"), transport="rest"),
    # VAL-006 is a 2026-01-11/01-23 requirement (a 400 error body with a populated
    # string `detail`). 2026-04-08 replaced this with the `messages[]` error envelope,
    # covered separately by the ERR-* checks in area_04_08_error.py (error.response_
    # envelope_schema / error.messages_non_empty / ERR-001 fields). VAL-006 is absent
    # from the 04-08 register, so it is version-scoped here to avoid false-flagging a
    # conformant 04-08 server that correctly returns the messages[] envelope.
    MCheck("validation.error_body", ["VAL-006"], "MUST", out_of_stock_resp, p_error_body,
           ["status:200", "set:detail=\"\"", "drop:detail", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", versions=("2026-01-11", "2026-01-23"),
           cfg_needs=("out_of_stock_id",), transport="rest"),
    # --- discount (capability-gated + config-gated on discount codes) ---
    MCheck("discount.single_applied", ["DSC-004", "DSC-011"], "MUST", disc_single_resp, p_disc_single,
           ["status:500", "drop:discounts", "drop:discounts.applied",
            "drop:discounts.applied.0.code", "set:totals=[]",
            "set:discounts={\"applied\":[]}", "corrupt-json", "empty"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount",), transport="rest", versions=V_0825,   # DSC-006 basis ruled `bullet` (D2-11a); attributed at 08-25 at W1 integration
           req_ids_map={"2026-04-08": ["DSC-006"], "2026-08-25": ["DSC-006"]}),
    MCheck("discount.applied_fields", ["DSC-012"], "MUST", disc_single_resp, p_disc_applied_fields,
           ["status:500", "drop:discounts.applied.0.title", "drop:discounts.applied.0.amount",
            "set:discounts={\"applied\":[{\"code\":$DVALID}]}", "corrupt-json"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount",), transport="rest",
           req_ids_map={"2026-04-08": ["DSC-023"], "2026-08-25": ["DSC-023"]}, versions=V_0825),
    # Renamed in substance, not in id (AMB-015, decision 52): the check no longer requires
    # accept-both, which the text does not require, but still refuses a silently swallowed
    # code. Re-mapped off DSC-029, which is retired at 2026-04-08 as a duplicate of DSC-006
    # and never existed at 2026-08-25, so that attribution dangled.
    MCheck("discount.multiple_accept_both", ["DSC-005"], "MUST", disc_multiple_resp, p_disc_multiple,
           ["status:500", "drop:discounts", "drop:discounts.applied",
            "set:discounts={\"applied\":[{\"code\":$DSECOND}]}",      # the FIRST code vanished
            "set:discounts={\"applied\":[{\"code\":$DVALID}]}",       # second code swallowed, no message
            "corrupt-json"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount.second_valid_code",), transport="rest",
           req_ids_map={"2026-04-08": ["DSC-006"], "2026-08-25": ["DSC-006"]}),
    MCheck("discount.accept_one_reject_one", ["DSC-007"], "MUST", disc_reject_resp,
           p_disc_reject_one,
           ["status:500", "drop:discounts", "drop:discounts.applied",
            "set:discounts.applied=[]",                                     # valid code NOT applied
            "set:discounts={\"codes\":[$DVALID,$DINVALID],\"applied\":[{\"code\":$DVALID},{\"code\":$DINVALID}]}",
            "corrupt-json", "empty"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount",), transport="rest",
           req_ids_map={"2026-04-08": ["DSC-030"], "2026-08-25": ["DSC-030"]}, versions=V_0825),
    # --- catalog (capability-gated; product from config/auto-discovery) ---
    MCheck("catalog.search_shape", ["CAT-012"], "MUST", catalog_search_resp, p_catalog_search,
           ["status:500", "drop:products", "set:products=\"x\"",
            "set:products=[{\"id\":\"p\"}]", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.search", transport="rest"),
    MCheck("catalog.lookup_inputs", ["CAT-017", "CAT-018"], "MUST", catalog_lookup_resp,
           p_catalog_lookup_inputs,
           ["status:500", "drop:products", "set:products=[]",
            "drop:products.0.variants.0.inputs", "set:products.0.variants.0.inputs=[]",
            "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",), transport="rest"),
    MCheck("catalog.empty_search", ["CAT-012"], "MUST", catalog_empty_search_resp, p_empty_search,
           ["status:500", "set:products=[{\"id\":\"x\"}]", "set:messages=[\"e\"]", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.search", transport="rest"),
    MCheck("catalog.lookup_by_variant", ["CAT-013"], "MUST", catalog_lookup_variant_resp,
           p_lookup_found,
           ["status:404", "set:products=[]", "drop:products", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", cfg_needs=("catalog",), transport="rest"),
    MCheck("catalog.search_requires_input", ["CAT-009", "CAT-010"], "MUST",
           catalog_searchless_resp, p_search_input_required,
           ["status:200", "corrupt-json", "empty"],
           capability="dev.ucp.shopping.catalog.search", transport="rest"),
    MCheck("catalog.lookup_dedup", ["CAT-015", "CAT-016"], "MUST",
           catalog_lookup_dup_resp, p_lookup_dedup,
           ["status:500", "set:products=[]",
            "set:products=[{\"id\":\"dup\"},{\"id\":\"dup\"}]",
            "set:products=[{\"id\":\"a\"},{\"id\":\"b\"},{\"id\":\"c\"}]",
            "corrupt-json", "empty"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           cfg_needs=("catalog",), transport="rest"),
    MCheck("catalog.lookup_unknown_partial", ["CAT-025", "CAT-020"], "MUST",
           catalog_lookup_unknown_resp, p_lookup_partial,
           ["status:404", "status:400", "drop:ucp", "set:products=[]",
            "set:products=[{\"id\":\"a\"},{\"id\":\"b\"}]", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           transport="rest"),
    MCheck("catalog.lookup_batch_too_large", ["CAT-026", "CAT-027"], "MUST",
           catalog_lookup_toolarge_resp, p_request_too_large,
           ["status:200", "status:413",
            "set:messages=[{\"type\":\"error\",\"code\":\"invalid\",\"content\":\"x\",\"severity\":\"recoverable\"}]",
            "corrupt-json", "empty"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           cfg_needs=("catalog.max_batch",), transport="rest"),
    # --- get_product (/catalog/product) + cursor pagination ---
    MCheck("catalog.endpoints_available", ["CAT-022", "CAT-023"], "MUST",
           catalog_endpoints_resp, p_getproduct_ok,
           ["status:404", "status:501", "drop:product", "corrupt-json", "empty"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           transport="rest"),
    MCheck("catalog.getproduct_both_id_kinds", ["CAT-014"], "MUST",
           catalog_getproduct_ids_resp, p_getproduct_ok,
           ["status:404", "drop:product", "set:product={}", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           cfg_needs=("catalog.variant_id",), transport="rest"),
    MCheck("catalog.getproduct_variant_first", ["CAT-032"], "MUST",
           catalog_getproduct_variant_resp, p_getproduct_variant_first,
           ["status:404", "drop:product",
            "set:product={\"id\":\"p\",\"variants\":[{\"id\":\"ucp_wrong_variant\"}]}",
            "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           cfg_needs=("catalog.variant_id",), transport="rest"),
    MCheck("catalog.getproduct_not_found", ["CAT-019", "CAT-020"], "MUST",
           catalog_getproduct_notfound_resp, p_getproduct_not_found,
           ["status:404", "status:400", "drop:ucp",
            "set:ucp={\"version\":\"2026-04-08\"}",     # envelope without status=error
            "drop:messages", "set:messages=[]", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", transport="rest"),
    MCheck("catalog.getproduct_selected", ["CAT-033"], "MUST",
           catalog_getproduct_configurable_resp, p_getproduct_selected,
           ["status:404", "drop:product.selected", "set:product.selected=[]",
            "drop:product", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup",
           cfg_needs=("catalog.configurable_product_id",), transport="rest"),
    MCheck("catalog.pagination_default_limit", ["CAT-024"], "MUST",
           catalog_paginated_search_resp, p_pagination_default_limit,
           ["status:500", "set:products=[]", "drop:pagination",
            "drop:pagination.cursor", "drop:pagination.has_next_page",
            "set:products=" + json.dumps([{"id": f"m{i}"} for i in range(11)]),
            "corrupt-json"],
           capability="dev.ucp.shopping.catalog.search",
           cfg_needs=("catalog.paginated_query", "catalog.paginated_total"),
           transport="rest"),
    MCheck("catalog.pagination_cursor_walk", ["CAT-024"], "MUST",
           catalog_cursor_walk_resp, p_pagination_cursor_walk,
           ["status:500", "set:products=[]",
            "set:products=[{\"id\":\"a\"},{\"id\":\"b\"},{\"id\":\"c\"},{\"id\":\"d\"}]",
            "set:pagination={\"has_next_page\":true}",
            "corrupt-json"],
           capability="dev.ucp.shopping.catalog.search",
           cfg_needs=("catalog.paginated_query", "catalog.paginated_total"),
           transport="rest"),
    # --- catalog over the MCP transport (JSON-RPC tools/call) ---
    MCheck("mcp.catalog_search", ["CAT-012"], "MUST", mcp_search_resp, p_catalog_search,
           ["status:500", "drop:products", "set:products=\"x\"",
            "set:products=[{\"id\":\"p\"}]", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.search", transport="mcp"),
    MCheck("mcp.catalog_lookup", ["CAT-017", "CAT-018"], "MUST", mcp_lookup_resp,
           p_catalog_lookup_inputs,
           ["status:500", "drop:products", "set:products=[]",
            "drop:products.0.variants.0.inputs", "set:products.0.variants.0.inputs=[]",
            "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",), transport="mcp"),
    # --- MCP JSON-RPC 2.0 transport conformance (2026-04-08) ---
    # MCP-003/004: the MCP checkout endpoint implements JSON-RPC 2.0 and exposes the
    # create_checkout OpenRPC operation via tools/call, returning a JSON-RPC 2.0 result
    # whose structuredContent carries the UCP object. (We assert the TRANSPORT envelope,
    # not the checkout-response shape — id/status are covered by the REST checkout checks
    # and are legitimately absent from an error result e.g. all-out-of-stock.)
    MCheck("mcp.checkout_via_tools_call", ["MCP-003", "MCP-004", "OVR-067"], "MUST",
           mcp_checkout_raw, p_mcp_result_envelope,
           ["set:jsonrpc=\"1.0\"", "drop:jsonrpc", "drop:result.structuredContent",
            "drop:result.structuredContent.ucp", "set:result={}", "status:500", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", transport="mcp", versions=["2026-04-08"]),
    # OVR-067 (added 2026-11-19): overview.md L1620 says a UCP MCP server MUST return the
    # UCP response payload in `structuredContent`. That is the exact field
    # p_mcp_result_envelope requires (a dict carrying `ucp`) and the exact field
    # drop:result.structuredContent and drop:result.structuredContent.ucp kill, so this
    # check already graded the sentence; only the attribution was missing. Rowed at
    # 2026-04-08 in place of a false `duplicate` waiver (see register OVR-067 notes).
    # MCP-003: JSON-RPC 2.0 conformance — an unknown METHOD yields a JSON-RPC error
    # object (-32601 method-not-found), never a result.
    MCheck("mcp.error_conformance", ["MCP-003"], "MUST",
           mcp_unknown_raw, p_mcp_error_envelope,
           ["drop:error", "drop:error.code", "set:error={\"message\":\"x\"}",
            "set:jsonrpc=\"1.0\"", "corrupt-json"],
           transport="mcp", versions=["2026-04-08"]),
    # MCP-006: the catalog MCP transport implements JSON-RPC 2.0 (result envelope).
    MCheck("mcp.catalog_via_tools_call", ["MCP-006"], "MUST",
           mcp_search_raw, p_mcp_result_envelope,
           ["set:jsonrpc=\"1.0\"", "drop:result.structuredContent",
            "drop:result.structuredContent.ucp", "set:result={}", "status:500", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.search", transport="mcp", versions=["2026-04-08"]),
    # MCP-001 ("when Lookup advertised, both lookup_catalog AND get_product MUST be
    # available"): this check probes the get_product conjunct; the lookup_catalog
    # conjunct is exercised by mcp.catalog_lookup above.
    MCheck("mcp.get_product_tool", ["MCP-001"], "MUST",
           mcp_get_product_raw, p_mcp_result_envelope,
           ["set:jsonrpc=\"1.0\"", "drop:result.structuredContent",
            "drop:result.structuredContent.ucp", "set:result={}", "status:500", "corrupt-json"],
           capability="dev.ucp.shopping.catalog.lookup", needs=("product",),
           transport="mcp", versions=["2026-04-08"]),
    # MCP-005: the get_order tool is implemented over MCP (create -> complete -> get_order).
    MCheck("mcp.get_order_tool", ["MCP-005"], "MUST",
           mcp_get_order_raw, p_mcp_result_envelope,
           ["set:jsonrpc=\"1.0\"", "drop:result.structuredContent",
            "drop:result.structuredContent.ucp", "set:result={}", "status:500", "corrupt-json"],
           capability="dev.ucp.shopping.order", needs=("product",),
           cfg_needs=("complete_payment",), transport="mcp", versions=["2026-04-08"]),
    # --- A2A transport conformance (2026-04-08) ---
    # A2A-001: the business agent returns the checkout inside an A2A Message DataPart
    # keyed `a2a.ucp.checkout` (checkout-a2a.md).
    MCheck("a2a.checkout_in_datapart", ["A2A-001"], "MUST",
           a2a_checkout_resp, p_a2a_checkout_datapart,
           ["set:jsonrpc=\"1.0\"", "drop:result.parts", "set:result.parts=[]",
            "drop:result.parts.0.data", "set:result={}", "status:500", "corrupt-json"],
           capability="dev.ucp.shopping.checkout", transport="a2a", versions=["2026-04-08"]),
    # --- cart (capability-gated; product from config) ---
    MCheck("cart.response_shape", ["CART-029"], "MUST", cart_create_resp, p_cart_shape,
           ["status:500", "drop:id", "drop:line_items", "drop:currency", "drop:totals",
            "corrupt-json"],
           capability="dev.ucp.shopping.cart", needs=("product",), transport="rest", versions=V_0825),
    MCheck("cart.line_item_shape", ["CART-031"], "MUST", cart_create_resp, p_cart_line_items,
           ["status:500", "set:line_items=[]", "drop:line_items.0.item",
            "drop:line_items.0.quantity", "drop:line_items.0.totals", "corrupt-json"],
           capability="dev.ucp.shopping.cart", needs=("product",), transport="rest", versions=V_0825),
    # --- totals invariants (prose-only, NOT schema-enforced) — run on the cart object ---
    MCheck("totals.subtotal_and_total", ["TOT-005", "TOT-006"], "MUST", cart_create_resp,
           p_totals_subtotal_total,
           ["status:500", "set:totals=[]", "set:totals=[{\"type\":\"total\",\"amount\":1}]",
            "set:totals=[{\"type\":\"subtotal\",\"amount\":1}]", "corrupt-json"],
           capability="dev.ucp.shopping.cart", needs=("product",), transport="rest", versions=V_0825,
           kills={"TOT-005": ['set:totals=[{"type":"total","amount":1}]'],      # no subtotal entry
                  "TOT-006": ['set:totals=[{"type":"subtotal","amount":1}]']}),
    MCheck("totals.additive_non_negative", ["TOT-015"], "MUST", cart_create_resp,
           p_totals_additive_nonneg,
           ["set:totals.0.amount=-1", "set:totals=[{\"type\":\"tax\",\"amount\":-5}]",
            "corrupt-json"],
           capability="dev.ucp.shopping.cart", needs=("product",), transport="rest", versions=V_0825),
    # NOTE: DSC-003 (case-insensitive discount codes) is NOT reference-gateable — the
    # Flower Shop golden rejects a lowercased code, so it doesn't satisfy that MUST. A
    # check for it would deviate on the known-good server, so it's deferred until a
    # golden that implements case-insensitive matching is available. (see AMBIGUITIES)
    MCheck("discount.empty_clears", ["DSC-002"], "MUST", disc_empty_clears_resp, p_disc_cleared,
           ["status:500", "set:discounts={\"applied\":[{\"code\":$DVALID}]}", "corrupt-json"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount",), transport="rest",
           req_ids_map={"2026-04-08": ["DSC-004"], "2026-08-25": ["DSC-004"]}, versions=V_0825),
    MCheck("discount.rejected_via_messages", ["DSC-006"], "MUST", disc_reject_resp,
           p_disc_rejected_msg,
           ["status:500", "drop:messages", "set:messages=[]",
            "set:messages=[{\"type\":\"warning\",\"code\":\"x\",\"content\":\"unrelated\"}]",
            "set:discounts={\"applied\":[{\"code\":$DVALID},{\"code\":$DINVALID}]}",   # "rejected" code applied
            "set:discounts=[{\"code\":$DINVALID}]",            # discounts present, not the typed object
            "corrupt-json", "empty"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount.rejected_messages",), transport="rest",
           req_ids_map={"2026-04-08": ["DSC-007"], "2026-08-25": ["DSC-007"]}, versions=V_0825),
    MCheck("discount.unknown_code_rejected", ["DSC-007"], "MUST", disc_unknown_resp, p_disc_unknown,
           ["status:500", "drop:id",
            "set:discounts={\"codes\":[$DINVALID],\"applied\":[{\"code\":$DINVALID,\"amount\":100}]}",
            "set:totals=[{\"type\":\"discount\",\"amount\":-100}]",          # priced as if applied
            "set:discounts=[{\"code\":$DINVALID,\"amount\":100}]",   # present, not the typed object
            "drop:status",                                      # not a checkout body at all
            "corrupt-json", "empty"],
           capability="dev.ucp.shopping.discount", needs=("product",),
           cfg_needs=("discount",), transport="rest",
           req_ids_map={"2026-04-08": [], "2026-08-25": []}),
]

# ---- runner: capability-gated, config-gated, kill-rate-validated -------------
import inspect as _inspect

def _excerpt(body, limit=500):
    """A compact, redacted excerpt of a response body for actionable failure evidence."""
    try:
        s = json.dumps(body, default=str)
    except Exception:
        s = str(body)
    if s is None:
        return None
    return s if len(s) <= limit else s[:limit] + " …(truncated)"

def _expand_mut(m, ctx):
    """Expand config-specific placeholders in a mutation to concrete JSON values, so a
    generic check can inject a concrete defect at kill-rate time.
      $CRED     -> the merchant's payment credential token (no-echo injection)
      $DVALID   -> a valid discount code
      $DINVALID -> an invalid/unknown discount code
      $DSECOND  -> a second valid discount code
      $PRODUCT  -> the merchant's primary product id (ctx.product_id)
      $PRODUCT2 -> a second distinct product id (config cart.second_product_id,
                   falling back to order.second_product_id)
      $DESTS / $FUL / $KEYS -> version-keyed wire fragments from
                   wire_shapes.shapes_for(ctx.version).placeholders(ctx) (D1-02): a
                   fulfillment destinations[] list, a whole fulfillment block, the
                   profile key-list field name — expanded FIRST so a mutant never
                   carries one version's literal shape into another version's server.
    """
    try:
        placeholders = shapes_for(ctx.version).placeholders(ctx)
    except ShapeUnsupported:
        # an unreviewed served version: the request builders already refuse (fetch_fn
        # raises -> the check is INCONCLUSIVE, the CLI reports `unreviewed-version`);
        # expansion must not crash the whole run on a mutation string it never reaches.
        placeholders = {}
    for k, v in placeholders.items():
        if k in m:
            m = m.replace(k, v)
    if "$PRODUCT2" in m:                     # before $PRODUCT ($PRODUCT is a prefix)
        p2 = (ctx.config.get("cart") or {}).get("second_product_id") \
            or (ctx.config.get("order") or {}).get("second_product_id")
        m = m.replace("$PRODUCT2", json.dumps(p2 or "__p2__"))
    if "$PRODUCT" in m:
        m = m.replace("$PRODUCT", json.dumps(ctx.product_id or "__p__"))
    if "$CRED" in m:
        toks = _cred_tokens(ctx.config.get("complete_payment"))
        m = m.replace("$CRED", json.dumps(toks[0]) if toks else '"__cred__"')
    if "$DVALID" in m:
        m = m.replace("$DVALID", json.dumps(_dvalid(ctx) or "__v__"))
    if "$DSECOND" in m:
        m = m.replace("$DSECOND", json.dumps(_dsecond(ctx) or "__s__"))
    if "$DINVALID" in m:
        m = m.replace("$DINVALID", json.dumps(_dinvalid(ctx) or "__x__"))
    return m

def _call_pred(fn, resp, ctx):
    """Call ANY predicate as p(resp) or p(resp, ctx) — ctx-aware predicates read config.
    Split out of _pred on 2026-12-22 so per_id_verdicts can call an id's own predicate;
    _pred keeps its signature, so every existing caller is untouched."""
    try:
        n = len(_inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        n = 1
    return fn(resp, ctx) if n >= 2 else fn(resp)

def _pred(chk, resp, ctx):
    """Call a predicate as p(resp) or p(resp, ctx) — ctx-aware predicates read config."""
    return _call_pred(chk.predicate, resp, ctx)

def all_checks():
    """The full check set: the version-adaptive core plus version-scoped extensions.
    Imported lazily to avoid a circular import (the version-scoped modules pull
    MCheck/_hdr from this module at their top level)."""
    import glob as _glob, importlib as _importlib, os as _os
    here = _os.path.dirname(_os.path.abspath(__file__))
    out = list(CHECKS)
    # auto-discover version-scoped sibling modules (merchant_checks_<ver>[_area].py):
    # each exports one or more CHECKS_* lists of MChecks. Discovery keeps parallel
    # area work additive — a new area module needs no wiring edits here.
    for f in sorted(_glob.glob(_os.path.join(here, "merchant_checks_*.py"))):
        mod = _importlib.import_module(_os.path.splitext(_os.path.basename(f))[0])
        for attr in sorted(dir(mod)):
            if attr.startswith("CHECKS"):
                out += list(getattr(mod, attr))
    from tls_check_01_11_01_23 import CHECKS_TLS
    return out + CHECKS_TLS

def version_locked(chk):
    """True iff `chk.versions` names a PROPER subset of the reviewed versions (V_0825): the
    check means something only there and is version-scoped away on every other served
    version. A check attributed at EVERY reviewed version (the C4 conversions carry
    versions=V_0825 so matrix.py can attribute them at 08-25) is unscoped — exactly like a
    versions=None check it still runs on an UNREVIEWED served version (merchant.py answers
    `support: unreviewed-version`, coverage null, and "deviations below are real").
    W1 integration: D1-15's versions=V_0825 had silently scoped the 22 core checks away on
    unreviewed versions; D5-11's preview-parity gate caught it."""
    return bool(chk.versions) and not set(V_0825) <= set(chk.versions)


def run_merchant_checks(ctx, checks=None):
    if checks is None:
        checks = all_checks()
    results, detail = [], []
    for chk in checks:
        rids = _rids(chk, ctx.version)   # register ids AT this server's spec version
        if chk.versions and ctx.version not in chk.versions and version_locked(chk):
            # this register id means something else (or nothing) at this server's
            # spec version — out of scope, never graded
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, "not-tested"))
            detail.append((chk, {"status": f"not-applicable (spec {ctx.version} out of scope)",
                                  "kill_safe": None})); continue
        if chk.transport and not getattr(ctx, f"has_{chk.transport}", True):
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, "not-tested"))  # not-applicable
            detail.append((chk, {"status": f"not-applicable (no {chk.transport.upper()} transport)",
                                  "kill_safe": None})); continue
        if chk.capability and chk.capability not in ctx.capabilities:
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, "not-tested"))  # not-applicable
            detail.append((chk, {"status": "not-applicable", "kill_safe": None})); continue
        if "product" in chk.needs and not ctx.product_id:
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, "not-tested"))
            detail.append((chk, {"status": "not-tested (no product)", "kill_safe": None})); continue
        missing = [k for k in chk.cfg_needs if not _cfg_has(ctx.config, k)]
        if missing:
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, "not-tested"))
            detail.append((chk, {"status": f"not-tested (needs config: {','.join(missing)})",
                                  "kill_safe": None})); continue
        try:
            golden = chk.fetch_fn(ctx)
        except Exception as e:
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, INCONCLUSIVE))
            detail.append((chk, {"status": f"error:{e}", "kill_safe": False})); continue
        clean = _pred(chk, golden, ctx)
        if clean == INCONCLUSIVE:            # e.g. schema oracle unavailable -> honest skip
            for rid in rids:
                results.append(CheckResult(rid, chk.keyword, "not-tested"))
            detail.append((chk, {"status": "not-tested (oracle unavailable)",
                                  "kill_safe": None})); continue
        muts = [_expand_mut(m, ctx) for m in chk.mutations]
        survivors = [m for m in muts if _pred(chk, mutate(golden, m), ctx) != DEVIATION]
        raw_survivors = [raw for raw, m in zip(chk.mutations, muts) if m in survivors]
        kill_safe = (clean == CLEAN and not survivors)
        status = clean if kill_safe else (clean if clean == DEVIATION else INCONCLUSIVE)
        # D1-12 + 2026-12-22: the VERDICT is per register id, not per check. Without this
        # an id whose own requirement the response satisfied inherited the other id's
        # deviation; see per_id_verdicts. Inert unless the check declares id_predicates.
        verdicts = per_id_verdicts(chk, golden, ctx, rids, status, kill_safe, raw_survivors)
        for rid in rids:
            rstatus, rsafe = verdicts[rid]
            results.append(CheckResult(rid, chk.keyword, rstatus, rsafe))
        # D1: carry the DOWNGRADED status, not the raw predicate result. merchant.py
        # reads detail["status"] for the PASSED bucket, checks_summary and junit_xml,
        # so recording `clean` here reported a check whose mutant SURVIVED as a pass
        # while the verdict correctly called it inconclusive.
        detail.append((chk, {"status": status,
                             "kills": f"{len(chk.mutations)-len(survivors)}/{len(chk.mutations)}",
                             "kill_safe": kill_safe, "survivors": survivors,
                             # D1-12: which declared kill proved which register id (raw
                             # mutation strings, before $-placeholder expansion)
                             "per_id": per_id_kills(rids, chk.mutations, chk.kills, raw_survivors),
                             # evidence for actionable reports: what the server actually returned
                             "observed": {"status": golden.status, "body": _excerpt(golden.json)}}))
    for _chk, d in detail:                # D1-10: runner detail carries the §2.3 skip class
        sc = skip_class(d["status"])
        if sc is not None:
            d["skip_class"] = sc
    return results, detail
