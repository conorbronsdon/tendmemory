# Draft and check subject rules

Use a subject registry when a team needs consistent names for the same
kind of memory. Start with the existing [lint warnings](SUBJECTS.md) to
spot names that may need to be reconciled. You can try rules in any
profile, including strict, before anyone approves them.

## Draft from the store

Choose a new, private file outside the store for the candidate. Shell
redirection replaces an existing file, so keep the live `subjects.yaml`
out of this step.

```sh
tendmem --store PATH subjects draft > candidate.yaml
tendmem --store PATH subjects check --file candidate.yaml
```

The draft lists exact subjects, types and modes from active, non-sensitive
records in `records/` and `review/`. It contains subject names, which may
still be confidential. It omits claims, sources, bodies, record IDs and
reader lists. Neither command opens a sensitive sidecar or contacts a
source. The draft and check count skipped sensitive stubs. They leave out
the inbox and history. A broken active file stops the scan so you can run
`tendmem --store PATH lint` and repair it before trying again.

A store with no public records yields `[]`. This covers no subjects.
Replace it with rules before requesting approval if you want to admit new
records. The draft reuses an identical rule across scopes. When two scopes
use the same subject with different types or modes, decide manually which
combinations should be allowed for the whole store.

## Edit the candidate

For example, you might replace several vendor entries with a rule allowing
the same field for any vendor. Keep a single project command exact.

```yaml
- prefix: vendor/*/approval-status
  types: [semantic]
  mode: pointer
- prefix: workflow/**
  types: [procedural]
- prefix: project/run
  types: [semantic, procedural]
  mode: value
```

| Rule | Matches | Outside the rule |
| --- | --- | --- |
| `vendor/*/approval-status` | `vendor/acme/approval-status` | `vendor/acme/us/approval-status` |
| `workflow/**` | `workflow`, `workflow/build`, `workflow/build/test` | `workflows/build` |
| `project/run` | `project/run` | `project/run/local` |

- Use lowercase subject paths up to 160 characters. Each segment starts
  with a letter or digit and can also contain dots, underscores and dashes.
  A single `*` occupies one segment. Only the last segment can be `**`.
  Quote patterns beginning with a star and subjects YAML might read as
  numbers or booleans, such as `"on"`.
- Include one or more distinct types from `semantic`, `procedural` and
  `episodic`. A record with no explicit type counts as `semantic`.
  Set `mode` to `pointer` or `value`, or omit it to allow either.
- Rules must be disjoint, even when they name different types. For example,
  `workflow/**` overlaps `workflow/build`. Narrow the first rule or combine
  the permitted types. Order never decides a match.
- Use a regular UTF-8 file up to 2 MiB without aliases, merge keys, links
  or duplicate fields. Keep private data out of the rules and comments.

## Try upcoming captures

```sh
tendmem --store PATH subjects test vendor/acme/approval-status --mode pointer --file candidate.yaml
tendmem --store PATH subjects test workflow/build --type procedural --file candidate.yaml
tendmem --store PATH subjects check --file candidate.yaml --json
```

`test` defaults to `--type semantic --mode value` and reports the matching
entry number or why the combination fails. Use fictional examples for
private subjects because arguments can appear in shell history.
`check` reports coverage, uncovered record IDs and reasons, and unused
entries numbered from one. An unused rule might be intended for a future
capture. It does not fail the check.

Both commands accept `--json` and default to the store's `subjects.yaml`
when `--file` is omitted. They return 0 for coverage or a match and 1 for
a mismatch or an unreadable or invalid registry. Parse and input errors go
to standard error. The report describes the file you supplied, regardless
of which rules have approval. It says nothing about source authority,
access or freshness.

## Request review

Place the reviewed file at `PATH/subjects.yaml`. Check the live file again.
Enable the module if it is off, then request a person's approval.

```sh
tendmem --store PATH subjects check
tendmem --store PATH config set modules.subject-registry true
tendmem --store PATH subjects request
```

The request prints a confirmation command for the person reviewing the
policy. Compare the SHA-256 digest from `check` with the pending request
and review the entire file, including broad wildcards and comments.
Digests normalize CRLF line endings to LF. No manual commit is required
to make the request. Preserve the approved file with the store, for
example in a separate commit, so clones also have those rules. See
[subject policy](SUBJECT_POLICY.md) for activation, updates and recovery.
