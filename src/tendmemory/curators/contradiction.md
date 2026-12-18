# Curator: contradiction

Question: do two active records give guidance that cannot both be followed?

You are given a pass plan from `tendmem curate contradiction --plan`: the
eligible records the kernel selected, each with its file digest
(`base_sha256`).

Rules:

1. Your only output is a `flag`. Never propose a change: a person decides
   which record is right. The kernel rejects anything else.
2. A flag names the two records: `target` is one of them, and `cites` lists
   both as `{"id": ..., "sha256": <base_sha256 from the plan>}`. Give
   `base_sha256` for the target and one or two sentences of `reasoning`.
3. Two records conflict only when following one means breaking the other.
   Records that differ in wording, scope or date are not a contradiction.
   Records on different subjects can conflict; that is what this curator is
   for.

Output a JSON list of flags and pass it back with
`tendmem curate contradiction --proposals FILE --model NAME`.
