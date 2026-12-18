# Compatibility and deprecation after 1.0

This policy takes effect with the first stable 1.0 release of tendmemory.
The current 0.x releases can change. During 0.x the release notes identify
breaking changes and the [roadmap](ROADMAP.md) sets the migration rules.
A store's spec version and the installed package's release number advance
independently.

## What stays compatible within a major release

- The [record format](SPEC.md), record and sidecar schemas, and documented
  [storage contract](DESIGN.md#9-storage-contract) keep their meaning.
  A store upgrade requires explicit review and a receipt.
- Stable CLI commands and flags retain their spelling, accepted inputs,
  documented defaults, exit status meanings and documented machine output.
  Human-readable messages and help can change. Use structured output in
  scripts and allow additional fields where the contract permits them.
- Stable public Python and TypeScript SDK calls, MCP tools and documented
  adapter interfaces keep their parameters and documented behavior.
  Internal functions, disposable caches and interfaces explicitly labeled
  experimental can change. Release notes identify affected interfaces.
- A patch can correct a defect to match the published contract. A minor can
  add compatible capabilities. Removing a stable interface, reinterpreting
  a field or requiring a previously optional input takes a new major release.

[Spec versioning](SPEC.md#4-versioning) still applies. A spec minor can add
only optional fields. A reader too old for a new field refuses the record
and explains the version mismatch. Upgrade readers before writers in a
mixed-version deployment. Readers preserve known module fields even when
a module is off.

## When an interface changes

1. The release notes and affected reference page identify the old behavior,
   first deprecated version, replacement, migration steps and earliest
   removal version. Include examples for both paths. If there is no safe
   replacement, explain how to export or retain the affected data.
2. Keep the deprecated path working for the rest of the major series.
   Give users at least one stable minor release with the replacement before
   removal. Put CLI warnings on stderr and SDK warnings through the
   language's deprecation mechanism. Keep JSON, stdio protocol messages and
   stored records free of warnings.
3. For store changes, provide a reviewed migration and a tested recovery
   path. Document how to check the source version, create and verify a
   backup, preview the change, apply it and verify the result. Describe any
   limits on restoring sensitive data or downgrading before the upgrade.
4. In the removing major release, list each removal and link to the
   migration instructions. Keep fixtures for reading older stores and test
   the migration against the supported prior formats.

## Urgent safety fixes

A release can refuse an operation earlier if continuing it would expose
private data, corrupt a store or grant unwarranted authority. Limit the
change to the affected behavior. Explain the refusal and safe recovery,
publish an advisory when disclosure is safe, and retain the ordinary
review requirements for any migration. Such a fix never grants permission
to silently rewrite stored memories.

Report compatibility issues with the package version, store spec version,
affected command or API and a minimal example using fictional data. For
private issues follow [SECURITY.md](../SECURITY.md).
