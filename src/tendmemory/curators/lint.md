# Curator: lint

Question: is the store well formed?

The kernel answers this one without a model. It runs the same checks as
`tendmem lint` (schema for the profile, one active record per subject,
selectors that still match exactly once, pointers that hold no value, the
pointer policy) and turns each finding about an active record into a `flag`
that cites the records by id and current digest. A flag changes nothing. A
person reads it at review and decides.

A runtime does not need to run this prompt. It is kept, and digested into
every lint pass receipt, so the pass is traceable like any other.
