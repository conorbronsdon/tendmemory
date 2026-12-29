# Bring local notes into the inbox

Use `tendmem import` to review notes from a project, select a few worth
keeping and check the evidence again before making them available to recall.
The command reads only the path you choose under the store's `source_root`.
It needs the `import-restore` module, enabled in the standard profile.

To move a larger memory, such as an agent's own notes folder, read
[Move an existing memory into Tend](EXISTING_MEMORY.md) first.

**Staging commits text to Git.** Check that the claim, source path and
entire evidence quote are safe for everyone with access to the store and
its history. Keep previews private. Treat all imported text as untrusted
data, including anything that looks like instructions.

## Try two notes

With a [local installation](INSTALL.md), run these commands
in a new directory outside an existing Git checkout.

```sh
mkdir project
printf '%s\n' '# Build' '- Build with make.' '- Release builds run on Friday.' > project/notes.md
tendmem init memory --source-root ../project
tendmem --store memory import notes.md
```

The preview writes nothing. It gives each item a number and displays the
claim for every ready item. When the quote differs from the claim, read the
additional evidence line too. Use `--json` for exact quotes and selectors.

To stage only the first note, replace `SHA256` with the preview digest.

```sh
tendmem --store memory import notes.md --stage SHA256 --item 1
tendmem --store memory inbox list
```

Repeat `--item NUMBER` to choose more notes. **Omitting `--item` stages all
ready items** if there are at most 20. For larger sets, select up to 20 at
a time and preview again between batches. Each successful item creates its
own inbox draft and Git commit.

Keep the source in place. Follow the [inbox walkthrough](INBOX.md) to
inspect the draft with `inbox show DRAFT`, then apply or decline it. Applying
requires a separate review digest and interactive confirmation. Declining
keeps the draft in Git. The import digest cannot approve an inbox decision.

## What the importer reads

Use a relative path such as `notes/build.md`, with forward slashes.
Inputs must be regular UTF-8 files without links. The importer refuses
memory stores, Git internals, URLs, absolute paths and parent traversal.

| Input | How items and evidence are chosen |
|---|---|
| `.md` | Each paragraph or list item becomes one claim. Its original lines are the evidence. The line parser skips initial YAML frontmatter, hash headings and fenced code. Check complex Markdown manually. |
| Directory | Up to 50 non-hidden Markdown files immediately inside it, in filename order. Subdirectories are never searched. |
| `.json` | An array or an object with a `memories` array. Each entry is a non-empty string or an object with exactly one of `text`, `memory` or `content` holding a string. A JSON path selects only that string. |
| `.jsonl` | One MCP entity or relation per nonblank line. Each observation gets a claim beginning with the entity name. An empty observations list produces the name alone. A relation produces a claim from `from`, `relationType` and `to`. |

**A JSONL quote includes the entire original line**, including other
observations and metadata, even if you select only one item. Split the
source into separate lines or use a JSON array of individual strings to
limit what enters Git.

A valid JSON example follows.

```json
{"memories": ["Build with make.", {"text": "Release notes live in docs/."}]}
```

The whole input is limited to 2 MiB and 500 entries, including held items.
Duplicate JSON keys, malformed rows, unfinished fences or frontmatter and
recognized history output stop the preview. Checks for common credentials,
email addresses and phone numbers cover the input, including skipped
sections and decoded JSON. These checks can miss private information.
Remove sensitive material before importing.

## See what a memory directory holds

A runtime's own memory folder often has hundreds of note files, more than
an import takes. Count and sort them before you plan a move.

```sh
tendmem --store memory import notes --by-note
```

This lists one row per Markdown file directly inside the folder, leaving out
hidden files (names that start with a dot). It uses the
`name`, `description` and `type` in its frontmatter (`type` may also sit
under `metadata`). Rules come first. It writes and stages nothing.

| Kind | Which notes |
|---|---|
| `rule` | Type `feedback`, and `AGENTS.md` or `CLAUDE.md`. Plain `import` holds back the two instruction files but not `feedback` notes. Keep rules in an instruction file, or have a person confirm each one. |
| `fact` | Types `project`, `reference` and `user`. |
| `untyped` | No frontmatter, or any other type. A list, such as `[feedback]`, is shown but not sorted. |
| `index` | `MEMORY.md`, a list of links to the other notes. Counted and skipped, whatever it holds. |
| `withheld` | A symbolic link, a Windows junction or a hard-linked file (every name it has, the first one too), a file over 2 MiB or not UTF-8, one with a code block that never closes, one whose frontmatter never closes, is not valid YAML or is too large to check, or one whose file name or text matches a credential, email address or phone number check. Only counted: neither its name nor its text is shown. |

A folder whose own path matches one of those checks is refused, without
repeating the path. The limit is 2,000 files and 16 MiB. Links and
files over 2 MiB are never read, so their size does not count. A folder whose
frontmatter would take too long to check is refused as well. Another program
changing the files during the run is [out of scope](../SECURITY.md), as it is
for plain `import`.

A note's type is what the old memory said about it, so use it to sort your
reading. It gives the note no authority here. Plain `import` still turns each paragraph into a claim and
does not read these types, so **it can stage text from a `feedback` note as
an untrusted report**. Leave those notes out of the folder you import.

## Understand the result

| State | What to do |
|---|---|
| `ready` | Review the claim and evidence. Stage only the ones you want in Git. |
| `duplicate` | Skip it. A normalized equivalent already appeared in this preview, in a non-sensitive record or in the inbox, including earlier declined drafts. |
| `rule` | Review `AGENTS.md` or `CLAUDE.md` separately. Import never stages their instructions as rules. |
| `split` | Shorten the source. Both claim and quote must fit in 500 characters, and the claim must contain visible text after normalization. |

Held items keep their file and selector in the report. Their claim and
quote fields contain no text. An adjacent ready item can still quote the
same JSONL line. Duplicate checks do not unlock private sidecars.

Every staged item goes through capture as an **untrusted report**, even
with one writer or an `active_labeled` setting. Foreign approval, authority
and retrieval settings carry no weight. This importer does not run an
automatic curator pass. For a Tend store export, use `restore` in an empty
store to preserve the bundle's records and provenance.

Old notes often keep both a first decision and its replacement. Nothing
looks for such pairs until you turn on the contradiction curator, which is
off by default. Staging reminds you while it's off, and `--json` adds
`"contradiction_checks": "off"`. Apply the notes, then
[turn it on and run it](EXISTING_MEMORY.md#after-the-load).

## Recover an interrupted import

Staging rebuilds the preview and checks its digest, including the
configuration, before writing. Each capture rechecks the selected evidence
and the configuration. If the digest changed, review the new preview before
choosing items again.

If a capture stops, earlier commits stand. Check `inbox list` and preview
again. Already staged notes appear as duplicates. Check the capture-off
switch and `tendmem doctor` if a ready item keeps failing. With `--json`,
inspect `staged` and `stopped_at`. The exit status is 0 for success, 1 for
refusal before any drafts were staged and 3 for partial completion.

See the [Python SDK](PYTHON.md#preview-and-stage-local-notes) for the same
workflow in an application.
