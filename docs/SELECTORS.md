# Find a source before capture

A selector tells Tend which part of a file to check on future reads.
Run `tendmem suggest` before capture when you know the claim but need
help choosing that part. By default it checks the current files and
writes nothing.

## Save your first memory interactively

In a private terminal, run the following from a store with a configured
local source root.

```sh
tendmem suggest --capture
```

1. Enter a non-sensitive fact, such as **Run tests with npm test.**
   Tend looks for a matching definition, in this case the test script
   in `package.json`. You can also supply `--source PATH` to focus on
   one file, or `--source PATH --select JSON` for an exact selector.
   If you name a file and Tend cannot infer a selector, the guide asks
   for a Markdown heading, first-column row key, line range or structured
   field such as `$.scripts.test`, depending on the file. Open the file
   separately to find the name. The guide does not list its contents.
2. Choose a suggestion by number. Read the selected text as data. If
   it supports the claim, give the claim a subject such as
   `project/tests/quick`. Strict stores also ask for a reader alias.
3. Review your inputs. Type `save` to capture a record or, with several
   writers, to create an [inbox draft](INBOX.md). Press Enter at any
   prompt to cancel. To see the result, run `tendmem recall tests`
   after the record is active.

This saves the claim, selector and digest without copying the excerpt
into the record. The guide checks the selection again when saving.
If its value, JSON type or the store configuration changes, start over.
The source is attributed by the ordinary capture rules. Typing `save`
does not attest a claim or raise its authority.

The guide displays up to 2,000 characters of selected text and refuses
longer spans. Use a narrower selection for a large file. Use
`tendmem capture` for pointers, private data, several sources or
noninteractive scripts. Plain `suggest` and `suggest --json` stay
read-only and omit source text.

## Try it with the demo

Run `tendmem init --demo` and replace `PATH` with the printed **Value store**
path. These examples use a POSIX shell.

```sh
tendmem --store PATH suggest --claim 'Check Corvane Hosting in ops/approvals.md.'
```

The suggested source is `ops/approvals.md`. The selector picks the row
whose first cell is `Corvane Hosting`. To test a more specific selector,
name the key column and the fields a pointer should return.

```sh
tendmem --store PATH suggest --source ops/approvals.md \
  --select '{"kind":"table_row","key_column":"Vendor","key":"Corvane Hosting","columns":["Status","Date"]}'
```

Tend checks that the selector matches exactly once. It still checks the
whole row for changes, even when a pointer returns only two columns.

## Attach a source to a new memory

For a local project, set `--source-root` when you create the store. All
paths below are relative to that source root. In a project where `npm test`
runs the quick suite, try the following.

```sh
tendmem --store PATH suggest --claim 'Run the quick suite with npm test.'
```

Inspect the definition in `package.json` and check that it supports the
claim. To accept a suggestion, copy its `--source` and `--select` pair
into your capture command.

```sh
tendmem --store PATH capture --subject project/tests/quick \
  --claim 'Run the quick suite with npm test.' \
  --source package.json --select '{"kind":"json_path","path":"$.scripts.test"}' \
  --invalidated-if 'event:The quick suite moves to another command.'
tendmem --store PATH recall 'quick suite'
```

Capture reads the definition again and records its digest. Editing another
script leaves this check unchanged. Changing the test script makes recall
show **source changed**. With several writers, capture first creates an
[inbox draft](INBOX.md).

Always pass `--select` when the source is a file. A quote on its own is kept
as text and never compared with the file, so the memory stays
**unverifiable** and recall cannot say that the file changed. Capture warns
when this happens. If you want any edit to count, use `{"kind":"whole"}`.

## Record an approach you rejected

"We tried this and it failed" is worth keeping, because the code does not
show it. Written loosely, it turns into a permanent "don't" that outlives its
reason. Say these four things:

1. **What was tried, and where.** Name the project part, not the whole idea.
2. **Why it failed.** Cite the written result, or the session if there is
   none.
3. **What would reopen it,** as `--invalidated-if`. Repeat it for each reason.
   Use `event` for one that no file shows.
4. **The version or setting it depends on.** When there is one, cite that line
   too. After an upgrade, recall says the source changed, so the reader knows
   to check again.

```sh
tendmem --store PATH capture --subject project/infra/upload-worker/queue-batch-mode \
  --claim 'Batch mode in the upload worker was tried and rejected: a restart lost files.' \
  --source worker/package.json --select '{"kind":"json_path","path":"$.dependencies.acme-queue"}' \
  --source docs/trials/queue-batch-mode.md --select '{"kind":"heading","heading":"Result"}' \
  --invalidated-if 'source_changed:The queue client is upgraded.' \
  --invalidated-if 'event:Uploads become safe to repeat.'
```

Write or approve each one yourself. Tend never creates them on its own.
`source_changed` is stored with the first source, so put the version first. See
[a complete example](../examples/records/queue-batch-mode-rejected.md).

## What Tend recognizes

| Mention in the claim | Suggested span |
| --- | --- |
| `make test-fast` | A simple Makefile target, its prerequisites and consecutive tab-indented recipe lines. Check custom rules, continuations and included files yourself. |
| `npm run test:ci`, `pnpm run build`, `yarn test` or `bun run dev` | The matching entry in the scripts object of package.json. |
| `$PORT` or `TEST_MODE` | An assignment in .env.example, .env.sample or .env.template. The template describes the configuration a project expects. It cannot verify a running process's value. |
| `Setup in docs/start.md` | Text under a matching Markdown heading, ignoring headings in code fences. |
| `Corvane Hosting in ops/approvals.md` | A Markdown table row keyed by its first cell. |
| `$.service.port in config/dev.yml` | A named JSON or YAML field. |
| `scripts/build.sh` | A small text file in full. Any edit changes its digest. |

Use `--source` to focus on a single file, for example a nested
`client/package.json` or a path that contains spaces. If several rows
match, choose a unique key column. For repeated headings, qualify the
level using a selector such as `{"kind":"heading","heading":"## Setup"}`.
A line range can move when text is inserted above it.

## Automation and privacy

Add `--json` to receive `suggestions` and `notes`. Each suggestion has
`ref`, `select` and `reason`. Exit status 0 means at least one suggestion
passed. Status 1 means none passed or the store refused the read. Check
stderr for a refusal. Invalid command syntax exits 2.

The command checks up to eight paths and twelve selectors per invocation.
It uses local UTF-8 files under the configured root, skips links, memory
stores and live .env files, and never executes a command it finds. It
prints selector metadata only. Paths, heading names, table keys and
patterns can still be sensitive. Keep private material out of command
arguments. The built-in checks for credentials, email addresses and phone
numbers can miss other kinds of private data.
