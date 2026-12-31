# Search a batch with a temporary index

Use the optional `hybrid-index` module when several questions share a store
or when exact phrases and entity names should rank higher. The module is
off by default. It runs locally without embeddings, a model key or an
extra package.

```sh
tendmem --store PATH config set modules.hybrid-index on
tendmem --store PATH recall "Acme Hosting" --subject vendor
printf '%s\n' '["Acme Hosting","planned migration","release 2026-10-05"]' |
  tendmem --store PATH recall --batch --json
```

A batch accepts one JSON array of 1 to 32 query strings on standard input.
The Python SDK offers the same operation through `Memory.recall_many`.
Queries share the token and source-read budgets. Each query receives an
equal share of the remaining tokens, so an empty result leaves more room
for later queries. Source checks spend the shared read budget in query
order. Check each frame's read state before using its contents.

## What changes in search

A single call, including a batch, builds one temporary map from each word
to the positions of eligible records containing it. With `--match any`,
the search considers records containing at least one term. With
`--match all`, it considers records containing every term. The ordinary
scorer checks the subject filter and the lexical match in both cases.
Browsing a subject without query text keeps the usual order.

The index uses the same word comparisons as ordinary recall, including
English endings and filler. Phrases and entity names compare exact words.
For a matching record, the following bonuses can change its position.

- **Phrase** counts as one more matching word if two or more query words occur together
  in order, as the complete query, within the subject, claim or a single
  entity. For example, “Acme Hosting” earns this bonus in “Use Acme
  Hosting” and misses it in “Acme provides hosting”.
- **Entity** counts as two more matching words if the complete query matches a complete
  entity name. The two bonuses can combine. Repeating an entity adds
  nothing.
- **Episodic ties** favor an explicit `YYYY-MM-DD` in the query matching
  the record's `valid_from`. This is when the claim became valid, which
  can differ from the event date. A second tie breaker favors a matching
  event stage when the query names just one stage. English cues are
  `upcoming` or `planned`, `past`, `done` or `completed`, `cancelled`
  or `canceled`, and `considered`. A date or cue alone cannot make an
  otherwise unmatched record appear. For example, use `planned migration`
  with the default `any` to favor plans among migration records that
  omit the word “planned”.

Remaining ties follow the ordinary retrieval hints, the length of the
matched query words and record ID. No
bonus changes a record's status or authority. Untrusted matches stay in
their own final section, and their words and frequency cannot change
another record's score. The eligible match set stays the same, but a
different order may change which frames fit the budget.

## Lifetime and cost

Each call still checks eligibility across the store before searching.
The index uses memory proportional to the distinct word and record
pairs. It is most useful for batches of selective queries. A single or
very broad query can take longer because of the extra indexing work.

The index stores no sensitive words. When the caller can read a
sensitive record, recall scores it directly for each query. The index
keeps only its position in that call's snapshot. The next call starts
over, including after an erase, a key change or expiry.

No index file or query history is created. Normal source checks and
configured read receipts still apply. The session-start hot set in
`.derived/INDEX.md` is independent. To return to ordinary scoring, run
`tendmem --store PATH config set modules.hybrid-index off`.
