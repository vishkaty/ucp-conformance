# Requirements Register

Machine-readable, **version-scoped** record of every normative UCP requirement the
tester checks. The register is the certification backbone: every test cites a row
here, and every MUST row must map to a test or a documented exemption (see the
traceability matrix). **Every row quotes the actual spec/schema text at the pinned
commit** in `conformance/SOURCES.lock.json` — no summaries, no paraphrase as source.

Layout: `requirements/<spec-version>/<area>.json`. Areas are merged by the build into
a single per-version register. One file per area keeps extraction reviewable.

## Row schema
```
{
  "id":            "AREA-NNN",            // stable id, cited by tests
  "requirement":   "one-line normative statement",
  "keyword":       "MUST | MUST NOT | SHOULD | SHOULD NOT | MAY",
  "source":        "repo:path#Lnn",       // pinned-SHA file + line/anchor
  "quote":         "verbatim text from the source (the normative sentence)",
  "versions":      ["2026-04-08"],         // version(s) this applies to
  "transport":     ["rest"],               // rest | mcp | a2a | embedded | any
  "testability":   "testable | needs-receiver | needs-oauth | manual | untestable",
  "role":          "business | platform | both | handler | spec-author | host",   // who the obligation binds (D2-08; lane per decision 27)
  "role_provenance": "agent-lock | not-agent-bound | client-bound-exemption | subject | direction | backported | review:<batch>",
  "normative_basis": "sentence | table | bullet | pseudocode | schema | definition | inferred",   // what carries the MUST (D2-11a; decision 29)
  "normative_basis_justification": "[<batch>] why an inferred/definition/bullet/table MUST stands",  // review outcomes only
  "official_oracle": true|false,           // does the official 01-23 suite corroborate?
  "browser_capable": true|false,           // can the CORS-limited web tool check it?
  "schema_enforced": true|false,           // caught by ucp-schema, or needs coded check?
  "notes":         "discrepancies / version deltas / why untestable"
}
```

`role` is REQUIRED on every mandatory (MUST / MUST NOT / SHALL / SHALL NOT / REQUIRED)
row and is the single field both lanes read: the merchant lane counts `business | both |
handler`, the agent lane `platform | both | host`, `spec-author` rows are speclint's
(`speclint`). Seeded by `requirements/tools/assign_roles.py` (idempotent: only
rows without a role are touched); rows it cannot resolve go to
`requirements/<v>/role_review_queue.json`, and the `register` gate is red until that
queue is empty — a reviewer sets `role` + `role_provenance: review:<batch>` (the batch
names a `coverage/review_signoffs.json` entry carrying the >=10% human sample, decision
13) or records the decision in `requirements/role_adjudications.json`. The agent
denominator lock (`agent/agent_denominator_lock.json`) must agree with the roles both
ways; regenerate it deliberately with `agent/agent_matrix.py --snapshot-lock "<note>"`.

`normative_basis` is REQUIRED on every mandatory row unless the row is listed in
`requirements/<v>/normative_basis_review_queue.json` (the nokw review set, D2-11b).
`requirements/tools/assign_normative_basis.py --apply` fills `schema` (source under
`source/`), `sentence` (a MUST-class keyword in the quote) and `pseudocode` (every cited
line inside a fence) mechanically and queues the rest; reviewed outcomes (`table`,
`bullet`, `definition`, `inferred`) are recorded in
`requirements/normative_basis_adjudications.json` with a justification, and
`definition|inferred` rows must be named by a `coverage/review_signoffs.json` batch
(decision 29: an inferred MUST is kept only with a written, signed-off justification).

The seven values, which partition by WHERE THE MANDATORY FORCE LIVES rather than by
what construct the quote sits in. That distinction is the whole taxonomy and it is
easy to get backwards, so it is written out here rather than left in the tool:

| value | what carries the MUST | assigned |
| --- | --- | --- |
| `sentence` | a mandatory keyword (MUST / MUST NOT / SHALL / SHALL NOT / REQUIRED) in the quote itself | mechanically |
| `schema` | the quote is a schema constraint, source under `source/` | mechanically |
| `pseudocode` | every cited line sits inside a code fence, an algorithm the prose specifies | mechanically |
| `table` | a `Yes`, `MUST` or `Cond.` cell in a column headed Required | review outcome |
| `bullet` | a list item under a keyword bearing lead-in | review outcome |
| `definition` | a definitional sentence; a downgrade candidate | review outcome, needs a sign-off |
| `inferred` | a MUST inferred from context, kept only with a written justification | review outcome, needs a sign-off |

Two consequences worth stating, because both have been got wrong in review. `table` does
NOT mean "the quote is a table row": a row of an operations table with no Required
column is a `definition`, which is why CHK-001 to CHK-005 carry that value at the two
2026-01 pins, and IDM-005 carries it as a row of the HTTP status code table, which has
no Required column either. The same ids are not a fixed answer across versions. At
2026-04-08 and 2026-08-25 the ids CHK-001 and CHK-004 are reused for text carrying MUST
inline, so they are `sentence` there; CHK-002, CHK-003 and CHK-005 are reused for SHOULD
text and carry no basis at all, since only mandatory rows get one; and IDM-005 does not
exist at those pins.

And `bullet` does NOT mean "the quote is a list item". Counting the quotes that BEGIN,
after optional indent, with a list marker, 175 rows qualify and 117 of them carry a
basis: 101 are `sentence`, 12 are `bullet` and 4 are `definition`. Those twelve are
IDM-002, IDM-003 and IDM-004 at each of the two 2026-01 pins, and CAT-024, CAT-025 and
CAT-026 at 2026-04-08 (ruled 2026-12-06) and again at 2026-08-25 (ruled 2026-12-07).
Re-measured 2026-12-07; the previous figures 172/111/98/9/4 were this file's state
before the 2026-08-25 batch, and an intermediate reading of 174/116/100/12/4 was taken
before the MCP-015 quote at 2026-04-08 was widened the same day to start with a list
marker, which is the 175th. There are FOURTEEN `bullet` rows in all: CAP-006 and
CAP-007 at 2026-08-25 also rest on a keyword bearing lead in, and neither quote begins
with a list marker, which is this paragraph's point put the other way round. What matters is
whether the lead-in carries the keyword, not whether the quote is a bullet. The counts
name their detector because a count with an unstated one is not reproducible, and the
nine are enumerated as well because a bare count goes stale on the next relabel, as one
did here when CHK-017 left this class and again when the three CAT rows joined it. Widening either class to key on construct would
move rows into a class that needs no sign-off, routing them around decision 29.

And a `Cond.` CELL in a column headed Required DOES qualify as `table`, ruled by the
owner on 2026-12-06. The class wording named Cond. as a marker, and across the four
vendored trees no table has a column headed Cond. at all, so the marker can only refer
to a cell value: counting pipe tables that carry a delimiter row, outside code fences,
in every `.md` of the four vendored trees gives 496 tables (75 at 2026-01-11, 91 at
2026-01-23, 149 at 2026-04-08, 181 at 2026-08-25) and zero header rows containing
"cond"; it occurs only as a cell value, on 10 lines at 2026-04-08 and 12 at 2026-08-25.
Narrower and wider detectors (`docs/` only, 490; fenced tables included, 504) agree on
the zero. Twelve rows rest on this reading, six at each of 2026-04-08 and 2026-08-25
(SIG-012, SIG-015, SIG-016, SIG-017, SIG-018 and SIG-021 at both), in three different
tables of `signatures.md`;
each with a column headed Required: SIG-012 is the `Content-Digest` row of the Headers
table (L168), reading `Cond.*`; SIG-017, SIG-018, SIG-016 and SIG-015 are component
rows of the REST Request Signing table (L191), reading `Cond.\*`, `Cond.\**`,
`Cond.\***` and `Cond.†`; SIG-021 is a component row of the REST Response Signing
table (L289), reading `Cond.*`. In each the footnote that resolves the condition uses
the word Required. A weaker cell, `Optional` or a bare `SHOULD`, does not qualify, and
neither does a table with no Required column, which stays `definition` or `inferred`.

And `definition` carries a second condition that is as load bearing as the first and was
not written down here until 2026-12-06: the sentence must be the ONLY place the shape,
binding or term is stated at that pin. Read literally, a statement that also appears in
a file under `source/` is not a `definition`, which is why CHK-018 to CHK-022 and DSC-032
are `inferred` at 2026-04-08 while the same five table rows and the same consent sentence
are `definition` at the two 2026-01 pins: `rest.openapi.json` declares those verbs and
paths. The divergence is a change of reading and not a difference between the pins (the
01 era OpenAPI files declare them too), it is recorded in `DECISIONS.md` row 50, and it
routes nothing around review, because `definition` and `inferred` need the same sign-off.

## Verdict rule reminder
A MUST row → `deviation` when violated (blocks aggregate green). SHOULD → `advisory`.
MAY → `informational`. A row not exercised → `not-tested` (also blocks aggregate green).
Never collapse a transient/timeout into pass or fail; that is `inconclusive`.
