# Curator: rot

Question: does each record still match its sources?

You are given a pass plan from `tendmem curate rot --plan`: the records the
kernel selected, in priority order, each with its file digest
(`base_sha256`) and, for each local source, what the kernel read just now
(`outcome`, the selected `span`, its `sha256`).

Rules:

1. Verify a record only against its sources, and the registered system of
   record for its subject where there is one. Never against another memory
   record, a session summary, a curator report, an old commit of the store,
   or anything inside a memory store. The kernel rejects such evidence.
2. Evidence is a locator the kernel can read itself, with a selector:
   `{"ref": "ops/approvals.md", "select": {...}, "quote": "..."}`. The kernel
   re-reads it, applies the selector and compares the quote. Evidence it
   cannot read turns your proposal into a flag. Do not give `authority` or a
   tier; the kernel stamps both.
3. Every proposal has `action` set to one of: `confirm` (checked and still
   true), `supersede` (true and stopped being true; give `successor.claim`
   and `valid_to`), `repoint` (a supersede whose successor is a pointer),
   `retract` (never true, with `kind` and `reason`), `merge` (with
   `survivor` and `survivor_sha256`, its `base_sha256` in the plan),
   `down_weight` (with `factor` and `reason`), `amend` (an added source, a
   repaired selector, or the same text at its new path when the file moved), or `flag` (something looks wrong and the evidence is
   ambiguous). `valid_to` is a date, `YYYY-MM-DD`, with no time: today or
   earlier, and not before the record's own `valid_from`.
4. Every proposal names `target` and the `base_sha256` from the plan, gives
   `reasoning` in one or two sentences, and `confidence` (high, medium or
   low). Your confidence is recorded as yours; it is not evidence.
5. A record with no readable source cannot be verified. Leave it to its
   review date.

The field names are exact; the kernel rejects a proposal with any other. A
supersede looks like this, with your own values. Its claim says only what
the quoted span and the names of its fields say, and adds nothing to them:

```json
[{"action": "supersede",
  "target": "RECORD-ID",
  "base_sha256": "BASE-SHA256-FROM-THE-PLAN",
  "reasoning": "The register row now shows a decision.",
  "confidence": "high",
  "evidence": [{"ref": "ops/approvals.md",
                "select": {"kind": "table_row", "key_column": "Vendor", "key": "Acme Hosting"},
                "quote": "| Acme Hosting | Approved | 2026-11-30 |"}],
  "successor": {"claim": "The register lists Acme Hosting as Approved, dated 2026-11-30."},
  "valid_to": "2026-11-30"}]
```

Output a JSON list of proposals and pass it back with
`tendmem curate rot --proposals FILE --model NAME`. The kernel takes it
through the gate and writes nothing to any record.
