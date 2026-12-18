# Spot overlapping memories

Run `tendmem --store PATH lint` to find active records that might name the
same fact differently. The check runs in every profile. An exact duplicate
in the same scope is an error. A possible naming collision is a warning
and leaves both records unchanged.

For example, a store might have two records with subjects
`vendor/acme/approval` and `vendors/acme/approvals`. If their IDs are
`vendor-review` and `approval-note`, lint suggests these inspections.

```sh
tendmem --store PATH why approval-note --json
tendmem --store PATH why vendor-review --json
```

Compare `subject`, `claim`, validity dates and sources. Verify each claim
against its current source. If the records cover different decisions,
keep both. If one is obsolete, use the [review workflow](REVIEW.md)
to correct it. Reuse the chosen subject in future captures.

## What the check notices

| Example subjects | Reason for a warning |
| --- | --- |
| `company/policy`, `companies/policies` | Common English singular and plural forms |
| `project/test_command`, `project/test-command` | Dashes, dots and underscores between words |
| `vendor/acme/approval`, `vendor/acme-hosting/approval` | Same final field under related sibling names |
| `project/deploy`, `project/depoly` | One pair of adjacent letters transposed |
| `vendor/acme/approval`, `vendor/acme/aproval` | A letter added or dropped |

To keep similar projects from generating a flood of warnings, a shared
field alone is insufficient. The sibling check looks for an added
qualifier on the parent name. The spelling check looks for one substitution
in a word of at least five letters, a missing letter from such a word, or
a transposition in a word of at least four letters. It skips numbered
words, so `release/service00001` and `release/service00002` stay distinct.

The comparison uses active subjects in the same scope. Inbox drafts,
retired records and sensitive sidecar entries do not participate. Messages
show validated record IDs and the reason for the match. Lint reports up
to 50 example pairs in a stable order and indicates when more remain.

These heuristics cannot identify arbitrary synonyms or decide whether
two statements conflict. They neither enforce a prefix list nor rename
subjects. The proposed [subject registry](MODULES.md#8-subject-registry)
is a separate feature.
