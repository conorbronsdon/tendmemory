# Instructions for coding agents

This repository is a design (documents, two JSON Schemas, example records and
a conformance suite), the kernel's foundation in `src/tendmemory/` (slice A:
the record model, the file store, capture, `get`, `lint`, `doctor` and
configuration), and the eval fixtures in `eval/`. Recall, curators, the eval
harness and the adapters are not built yet. `docs/IMPLEMENTATION.md` says what
the code covers.

- The record format is defined by `docs/SPEC.md` together with
  `docs/record-schema.json` and `docs/sidecar-schema.json`. The schemas cover
  field rules; SPEC adds file rules (frontmatter, empty stub bodies, span
  digests). Change the spec or schema first, then the docs and examples that
  describe it.
- Run `python conformance/check.py` (needs `jsonschema` and `pyyaml`) after
  any change to a schema, an example or `conformance/record-cases.json`, and
  `python eval/tools/check_fixtures.py` after any change under `eval/`. Run
  `pytest -q` (after `pip install -e ".[test]"`) after any change to the code.
  CI runs all three on every pull request and push to `main`.
- `conformance/record-cases.json` is edited directly. Add or fix cases
  together with the rule they test, or on their own to close a coverage gap,
  and keep accept and reject cases for each rule.
- Decisions and conformance tests in `docs/DESIGN.md` are numbered. Append new
  ones; never renumber.
- Do not name other memory products in the docs. Naming agent runtimes and
  citing papers is fine. This is a review convention, not a checked rule.
- Contributions are under Apache-2.0. Outside contributors sign off with a
  DCO (`git commit -s`). Maintainer commits, including agent-assisted commits
  authored by the maintainer, carry a `Co-Authored-By` trailer for the agent
  and no sign-off. An agent never signs off on anyone's behalf.
