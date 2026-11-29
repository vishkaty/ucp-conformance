#!/usr/bin/env python3
"""
jsonform.py — write a JSON file back in the form it already has.

Three writers in this tree rewrite a whole tracked JSON artifact in place: the
normative_basis review queues, the wave target files and the expiry register. A writer
with a fixed `ensure_ascii` reformats every file that disagrees with it, so the same
defect appeared three times in one afternoon: one queue carries its em dashes as real
UTF-8 while three carry them escaped, and `wave1_targets_0825.json` carries a real
section sign. Each reformat churned a long artifact, and two of them also have a
packaging bundle copy to re-sync, all over punctuation nobody edited.

`requirements/tools/assign_normative_basis.dump_like` solved this for the register files
and nothing else used it. This is that function, shared, with the detection made explicit
so it can be tested and so a file whose form is NOT one of the candidates is reported
rather than silently reformatted.

    from common.jsonform import dump_like, detect_form
    dump_like(path, doc)                 # write doc as path is already written

    python3 conformance/common/jsonform.py --selftest
"""
import json
import os
import sys

# The forms this tree actually uses. json.dump's own default is (None, True); indent 1, 2
# and 4 cover every tracked artifact, each with and without ASCII escaping.
INDENTS = (1, 2, 4)
DEFAULT_FORM = (2, True)


def detect_form(raw, doc):
    """The (indent, ensure_ascii) `raw` was written with, or None when no candidate
    reproduces it byte for byte. Comparing against the PARSED document is what makes this
    safe: a form that does not round-trip the file is not claimed."""
    for indent in INDENTS:
        for ensure_ascii in (True, False):
            if json.dumps(doc, indent=indent, ensure_ascii=ensure_ascii) + "\n" == raw:
                return (indent, ensure_ascii)
    return None


def dump_like(path, doc, default=DEFAULT_FORM):
    """Write `doc` to `path` in the form `path` already uses. Returns the form used.

    A file that does not exist, or whose bytes no candidate form reproduces (hand edited
    spacing, a trailing newline that is not there), is written with `default` — the caller
    gets the form back so it can say so rather than assume.
    """
    raw = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    form = None
    if raw is not None:
        try:
            form = detect_form(raw, json.loads(raw))
        except ValueError:
            form = None
    indent, ensure_ascii = form or default
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=indent, ensure_ascii=ensure_ascii)
        fh.write("\n")
    return form or default


def selftest():
    import tempfile
    bad = 0

    def case(label, ok, detail=""):
        nonlocal bad
        print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"  <-- {detail}"))
        bad += 0 if ok else 1

    doc = {"_about": "a section sign § and an em dash — here", "rows": [{"id": "X"}]}
    with tempfile.TemporaryDirectory() as td:
        # every form this tree uses round-trips, and a rewrite leaves the bytes alone
        for indent in INDENTS:
            for ensure_ascii in (True, False):
                p = os.path.join(td, f"f{indent}{int(ensure_ascii)}.json")
                raw0 = json.dumps(doc, indent=indent, ensure_ascii=ensure_ascii) + "\n"
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(raw0)
                got = detect_form(raw0, doc)
                used = dump_like(p, doc)
                with open(p, encoding="utf-8") as fh:
                    raw1 = fh.read()
                case(f"indent={indent} ensure_ascii={ensure_ascii}: detected, and a rewrite is "
                     f"byte identical",
                     got == (indent, ensure_ascii) and used == (indent, ensure_ascii) and raw1 == raw0,
                     f"detected {got}, used {used}, bytes {'same' if raw1 == raw0 else 'MOVED'}")

        # the point of the whole module: an edit must change only what was edited
        p = os.path.join(td, "edit.json")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        dump_like(p, {**doc, "rows": [{"id": "Y"}]})
        with open(p, encoding="utf-8") as fh:
            raw = fh.read()
        case("an edit to one field leaves a real section sign and em dash untouched",
             "§" in raw and "—" in raw and "\\u00a7" not in raw and '"id": "Y"' in raw,
             raw[:120])

        # a file with no form of ours is written with the default and SAYS so
        p = os.path.join(td, "odd.json")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write('{"_about":"compact, no newline","rows":[]}')
        used = dump_like(p, doc)
        case("a file in no candidate form falls back to the default and reports it",
             used == DEFAULT_FORM, str(used))

        # and a file that does not exist yet is created
        p = os.path.join(td, "new.json")
        used = dump_like(p, doc)
        with open(p, encoding="utf-8") as fh:
            raw = fh.read()
        case("a file that does not exist is created in the default form",
             used == DEFAULT_FORM and json.loads(raw) == doc and raw.endswith("\n"), str(used))

    print(f"\njsonform selftest: {'PASS' if not bad else f'FAIL ({bad} case(s))'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(selftest() if "--selftest" in sys.argv else (print(__doc__) or 0))
