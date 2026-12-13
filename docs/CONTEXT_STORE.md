# Point to workspace state and decisions

Keep project state and decisions in the files your team maintains. The
context adapter prints a proposed [source registry](MODULES.md#5-source-registry)
fragment for the files you name. Nothing runs automatically on startup.

## Draft a proposal

Use a store with `authority` and `source-registry` enabled, as in the standard
profile. Check that its `source_root` points to your workspace. For a new
store beside an existing directory called `workspace`, run
`tendmem init memory --source-root ../workspace`.

Suppose the workspace contains a state file at `state/project.yaml` and a
log at `state/decisions.md`. Supply a literal subject prefix and a file path
for each.

```sh
tendmem --store memory context draft \
  --state project/status state/project.yaml \
  --decision-log project/decisions state/decisions.md
```

The output includes review comments followed by a YAML list.

```yaml
- subject_prefix: project/status
  ref: state/project.yaml
  structured: []
- subject_prefix: project/decisions
  ref: state/decisions.md
  structured: []
```

Use `--json` for an object containing `advisory`, `entries` and `guidance`.
The draft checks file metadata only. It never searches your home directory,
enumerates a workspace, opens the designated files, changes the store or
writes to the workspace. File names and subject prefixes are visible in
the output. Use non-sensitive names.

- Repeat `--state` for additional state files. You can include one
  `--decision-log` or use it on its own. Each batch accepts up to 16
  nonempty files totaling at most 2 MiB. One invalid entry stops the batch.
- Paths are relative to `source_root` with forward slashes. Use ordinary
  Markdown, JSON, YAML or text files ending in `.md`, `.markdown`, `.json`,
  `.yaml`, `.yml` or `.txt`. Use letters, digits, underscores, spaces, dashes
  and dots, starting each component with a letter, digit or underscore.
  Links, hidden paths, remote locators and memory stores are excluded.
- Each prefix covers its exact path and descendants. For example,
  `project/decisions` includes `project/decisions/rollout` and excludes
  `project/decisions-old`. Use distinct files and disjoint prefixes without
  wildcards.

## Review what would gain authority

The proposal contains no selector and declares no structured fields. Even
after approval, those entries alone cannot give a quote or a resolved
pointer the `system_of_record` class. If an agent can edit the files, keep
them out of the registry. You can still use a pointer.

For a file controlled by an authorized maintainer, review whether a specific
field should carry authority. Pinning free text such as a whole Markdown
section can grant authority to everything in the selected span. Consider
who can change that content before granting it.

The draft leaves your existing `sources.yaml` untouched. Review existing
rules, especially broader prefixes for the same path. The first matching
entry wins. Merge the intended entries by hand into the store's
`sources.yaml`, preserving unrelated entries. Review the result with
`tendmem --store memory registry show`. Use
`tendmem --store memory registry approve` to request approval. A person
checks the file, source root and digest and confirms the request separately.

## Capture a pointer without copying the decision

This optional step reads the selected file. Suppose the log has a unique
`## Rollout` heading. Check the [selector](SELECTORS.md) first.

```sh
tendmem --store memory suggest --source state/decisions.md --claim 'Read Rollout.'
```

If the suggested selector identifies the right section, a separate capture
can point there. In this example the stored claim tells the reader where
to look. The source selector records a digest. Omitting `--quote` keeps
the decision text out of the record.

```sh
tendmem --store memory capture --mode pointer \
  --subject project/decisions/rollout --claim 'Read the rollout decision in the log.' \
  --source state/decisions.md --select '{"kind":"heading","heading":"Rollout"}' \
  --pointer state/decisions.md --pointer-select '{"kind":"heading","heading":"Rollout"}' \
  --invalidated-if 'event:The decision log moves.'
tendmem --store memory recall --subject project/decisions --resolve
```

Resolution reads and displays the current section. Check its authority
and read state before relying on the text.
