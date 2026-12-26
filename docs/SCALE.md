# File-store scale checks

The [roadmap](ROADMAP.md) calls for a generated 10,000-record store in CI
with published limits for recall, change detection and lint. The [local 10,000-record limits](#native-yaml-and-local-limits)
are provisional. CI runs the full measurement on changes to the kernel
on main and on manual dispatch. A release threshold still needs calibration
on the intended CI runner.

Intermediate revisions below identify local development builds. They may
be absent from a checkout with a combined commit. Use the kernel and
script digests to identify the measured code and run the same workload
on your own revision before adopting a limit.

## Run a small check

From a source checkout with Python, Git and the project dependencies
installed, run either command.

```sh
python ci/scale.py
python ci/scale.py --budget ci/scale-smoke.json
```

The first prints measurements. The second also compares each median with
the published smoke budget. Both work offline in temporary repositories
with a synthetic Git identity. There is no store argument. The script
imports the kernel from this checkout, including uncommitted source edits.

Use `--records` for 2 to 10,000 records and `--samples` for 1 to 9 timed
rounds. Each command has a 900-second timeout. The JSON report includes
all samples in milliseconds, medians, limits, failing operations, platform,
versions and SHA-256 digests for the script and kernel sources.

| Outcome | Exit | Meaning |
| --- | --- | --- |
| `measured` | 0 | Correct results, no budget supplied |
| `passed` | 0 | Correct results, every median at or below its limit |
| `failed` | 1 | At least one median above its limit |
| Diagnostic on stderr | 1 | Command failure, unexpected results, store mutation or changed kernel sources |
| Usage error | 2 | Invalid arguments or incompatible budget |

## What gets measured

The `local-table-v1` workload creates one standard-profile file store and a
sibling source repository. Each service has one record pointing to a keyed
Markdown table row, up to eight rows per file. Setup captures the first
record through the kernel, renders the rest with unique IDs, subjects,
claims, selectors and quote digests, then commits them in bulk. The source
changes from weekly to daily for the first service only.

Each round runs three fresh CLI processes in this order.

1. `recall release --budget 2000 --read-budget 10 --json` matches all
   records. The harness checks rank order, the first changed row, verified
   neighbors within the read budget, the unchecked state beyond it and
   the total including omitted matches.
2. `check --since BASE --json` compares against the source commit before
   the edit. Only records for the first file should be candidates. Exactly
   one should be affected and none unreadable.
3. `lint` must report zero errors and zero warnings.

Setup and the first warmup round are excluded. Timing covers wall time
from process launch through exit and output collection, including Python
startup and Git calls. Result validation happens after the timer stops.
The harness checks that the store's HEAD and clean Git status are preserved.
Caches can stay warm between processes. This exercise covers local reads.
It does not measure bulk capture, remote sources or database performance.

## Smoke measurements

Recorded on 2026-12-12 UTC against kernel commit `bcc1b5b` on Linux x86_64
with Python 3.12.14 and Git 2.56.1. Git used one thread each for grep,
packing and indexing, with detached maintenance and GC disabled. Each run
used 32 records, one warmup and three timed rounds. Values below are in
milliseconds, rounded to one decimal.

| Operation | Initial samples | Median | Repeat median | Smoke limit |
| --- | --- | ---: | ---: | ---: |
| Recall | 398.0, 402.9, 391.0 | 398.0 | 378.2 | 900 |
| Check since | 396.6, 458.9, 404.7 | 404.7 | 463.5 | 1000 |
| Lint | 599.6, 609.1, 610.4 | 609.1 | 622.3 | 1300 |

The smoke limit doubles the slowest initial sample for each operation and
rounds up to the next 100 ms. This gives a local regression check some
room for scheduling noise. Machine speed and filesystem behavior matter.
A smoke failure warrants comparing repeated measurements on the same host.

## Exploratory 10,000-record measurements

On 2026-12-12 UTC we compared three frozen source trees on the same shared
Linux x86_64 host. Each run regenerated 10,000 local records and 1,250
Markdown files in temporary directories. All used the command below,
one untimed warmup and one timed round. Each run checked the returned
records and store state. No run enforced a budget.

```sh
python ci/scale.py --records 10000 --samples 1
```

| Operation | Initial (s) | Fewer scans (s) | Per-operation caching (s) | Time saved from initial |
| --- | ---: | ---: | ---: | ---: |
| Recall | 54.788 | 34.635 | 27.562 | 49.7% |
| Check since | 29.048 | 14.248 | 15.269 | 47.4% |
| Lint | 131.743 | 88.103 | 37.953 | 71.2% |

The first tree included work in progress on top of
`6ee68798db10be8b6abf758114b1f43df2159d02`. The second changed only
`recordfile.py`, `store.py`, `checking.py` and `eligibility.py` to reuse
parsed records, retain source keys from the original comparison and
avoid repeating schema validation when recomputation left every
authority class unchanged.

The third tree added bounded in-memory caches in `recordfile.py` and
`schema.py`, enabled by `store.py`. During lint, each pass still reads
files and reuses a parse only for identical text. During recall and lint,
a successful shipped profile check can also satisfy the core schema
check on the same record because every profile includes the core. Caches
are cleared when the operation ends. Change detection did not use these
caches and ran slightly slower in the third sample.

The largest child process used 108.5, 109.1 and 140.0 MiB of resident
memory respectively. Separate Python cProfile runs on 96 records counted
YAML frontmatter parses falling from 192 to 96 for recall and change
detection, and from 480 through 288 to 96 for lint.

| SHA-256 | Digest |
| --- | --- |
| Initial | `eb2cabc75fcfce71aefa73ca7bda1b90f0024f1c5f4269b84af4dd2aa4dc2c0e` |
| Fewer scans | `2c0e7d3854bf8300b1fb0772d1d8cd36a83dc37c711e72f4fd3f92703b9422ef` |
| Per-operation caching | `1d24abaed73c02e567b7669140b081c3a494cf7746d275299948f0ac9c1f1109` |
| Benchmark script | `942111d284b96ec1a792903b2296d83b092174c74b3c391da8eacb62c292ba68` |

The host used an AMD EPYC 9V74 with a four-CPU quota, Python 3.12.14,
PyYAML 6.0.4, jsonschema 4.26.0 and Git 2.56.1 with the same settings
as the smoke run. Each job had a 20-minute limit and a 3 GiB per-process
address space limit. The supervisor checked temporary disk usage every
five seconds and stopped the job if usage exceeded 1 GiB or free space
fell below 4 GiB.

These single samples show what happened on this host. They cannot
establish variability, CI thresholds or a performance guarantee.

## Native YAML and local limits

A second comparison on 2026-12-12 UTC used three timed rounds after a
warmup on each frozen tree. Both jobs ran on the same shared Linux host,
with some overlap. Python 3.12.14, PyYAML 6.0.4 with LibYAML and Git 2.56.1
were installed. The table shows wall-clock seconds. Each sample passed
the workload’s correctness checks.

| Operation | Before, three samples | After, three samples | Median before → after | Local limit |
| --- | --- | --- | --- | ---: |
| Recall | 26.55, 26.98, 27.80 | 15.19, 15.20, 15.59 | 26.98 → 15.20 | 32 |
| Check since | 13.56, 13.91, 13.90 | 2.59, 2.50, 2.61 | 13.90 → 2.59 | 6 |
| Lint | 33.95, 33.64, 33.98 | 22.72, 22.10, 22.43 | 33.95 → 22.43 | 46 |

Between `2d0280d` and `5de9715`, simple YAML mappings began using the
native safe parser when available. Complex YAML, Unicode, parse errors
and installations without LibYAML use the original Python loader.
[A later change](#less-work-before-the-first-record) replaced that parser. This
workload uses simple ASCII records. A store full of multiline quotes or
international text can have different timings.

The local limit doubles the slowest updated sample and rounds up to
whole seconds. Run it on a comparable machine with the following command.

```sh
python ci/scale.py --records 10000 --samples 3 --budget ci/scale-local.json
```

A fresh store built from `0dfa8f3` passed those limits on the same host.
Medians were 15.41 seconds for recall, 2.72 for the change check and
21.82 for lint. This repeat used the local limits and left `--gate`
off. Retain the complete JSON report for each measurement.

## Faster parsing and validation

Three later changes cut the time a read spends on each record. None of them
stores anything between commands.

- Plain and single-quoted YAML values with ordinary punctuation, such as
  commas, semicolons, brackets and apostrophes, use the native parser.
- A record is first checked by functions compiled from the shipped schema.
  They can only say that a record is valid. Anything else goes to the full
  validator, which decides and writes the message.
- The regex selector skips text where no match could start.

On 2026-12-23, 500 records with three timed rounds on a busy 16-thread
Windows 11 laptop with Python 3.12 gave these medians in milliseconds.
The runs came one after the other, so treat the difference as approximate.

| Operation | Before | After |
| --- | ---: | ---: |
| Recall | 2839 | 1713 |
| Check since | 3462 | 3326 |
| Lint | 4033 | 2684 |

Stores with longer claims gain more, because this workload's short records
already used the native parser.

## Less work before the first record

Recall later stopped loading and repeating what it does not need. None
of these changes stores a record, parsed or not, between commands. The
source checks that recall already kept under `.derived/` are unchanged. A
profile of one recall over 500 records on a Windows 11 laptop, before
these changes, gave these approximate times in milliseconds.

| Part of one recall | Time |
| --- | ---: |
| Starting Python | 85 |
| Importing modules, `jsonschema` alone 111 | 290 |
| Building the command-line parser | 28 |
| Five Git calls | 200 |
| Reading and checking the records | 750 |

The largest parts of the last row were parsing YAML, reading files and
checking that each path is an ordinary file. The changes were:

- A small reader handles the plain block YAML that record files are written
  in, including non-ASCII text and literal blocks. It returns what the YAML
  loader would, or nothing, and then the loader reads the whole text. It
  replaces the native parser, so times no longer depend on LibYAML.
- `jsonschema`, `cryptography`, the HTTP client and the full command-line
  parser load only when a command needs them.
- One read no longer works out a record's authority twice, or asks the
  operating system about the same path twice, and one Git call covers both
  derived files.

GitHub's hosted runners timed 500 records on 2026-12-25 with Python 3.12,
alternating the two versions twice on the same machine with five timed
rounds each. These are the medians in milliseconds.

| Runner | Operation | Before | After |
| --- | --- | ---: | ---: |
| Windows | Recall | 1027, 1064 | 696, 693 |
| Windows | Check since | 2200, 2229 | 2009, 1961 |
| Windows | Lint | 1991, 2030 | 1756, 1747 |
| Linux | Recall | 386, 420 | 257, 269 |
| Linux | Check since | 333, 359 | 279, 288 |
| Linux | Lint | 673, 723 | 609, 618 |

## Recall on a store with history

Opening a store checks which receipts the kernel committed, and that reads
the Git history of `receipts/`. The first workload commits its records
together, so it shows almost none of that cost. `--history` runs the
`local-table-history-v1` workload instead: each record has a commit of its
own, and renewals then cover up to eight records each and add a receipt, as
everyday writes do. With 500 records that makes 564 commits. The Git objects
stay loose. `--history` cannot be combined with `--gate`.

```sh
python ci/scale.py --records 500 --samples 5 --history
```

Two changes came from measuring it. Neither saves anything between commands.

- The `tendmem` command starts that Git log before it loads the rest of the
  package, so the two overlap. The receipt check is the same. The early log
  names the commit HEAD held when it started. It is used only when HEAD still
  holds that commit, Git finished without an error, and the index, the
  command, the environment and the store's Git configuration are unchanged.
  Otherwise the check runs its own. A store with replace refs, grafts, a
  shallow history or a Git configuration that includes other files never
  starts early. Only recall does this.
- A record that passes its profile's schema is not checked against the core
  schema again, because every profile includes the core. A record that does
  not pass gets both checks in full.

On 2026-12-26, on a quiet Windows 11 laptop with Python 3.11, the three
versions took turns on the same two 500-record stores, twelve timed recalls
each. These are the medians in milliseconds.

| Store | Before | Early Git log | Early log and one schema check |
| --- | ---: | ---: | ---: |
| With history | 1022 | 908 | 866 |
| Without | 751 | 739 | 684 |

Runs made while the laptop was busier were slower for all three versions, in
the same order on the store with history.

## Establish the 10,000-record CI budgets

Measure on the intended CI runner class first. Keep the candidate revision,
runner details, dependency versions and raw reports from several independent
jobs. Review variation between jobs before publishing limits. Avoid
extrapolating from 32 records.

```sh
python ci/scale.py --records 10000 --samples 3 > calibration.json
```

Publish a budget file with the same fields as `ci/scale-smoke.json`, using
`records` of 10000 and reviewed median limits in milliseconds for all three
operations. The workload, record count and sample count must match exactly.
Run a fresh job against those limits.

```sh
python ci/scale.py --gate --records 10000 --samples 3 --budget ci/scale-10000.json > scale.json
```

The proposed `ci/scale-10000.json` file awaits calibration. The `--gate`
flag requires the full size, at least three samples and a matching budget.
For the [release packet](RELEASE.md), attach the reviewed CI result to
`0.4/scale` with the revision and published limits. Verify that the process
exited zero, `gate` is true and `status` is `passed` on that candidate.

## Eight lookups in one batch

For a separate Linux comparison, run the following command from the
checkout. The default uses 1,000 synthetic records. Use `--records 17`
for a quick smoke check.

```sh
python ci/scale_batch.py
```

The `eight-pairs-v1` workload generates a fresh local schedule store for
each setting of `hybrid-index`. Each of eight queries names two distinct
services in reverse order. Equal scores should sort by ID. The final query
also names a record due for review today, which should stay out of the
results. The first service's source has changed. The other 15 returned
services should verify.

An untimed Python SDK `Memory.recall_many` call warms each store. The two
timed groups are eight sequential `recall --json` processes and one
`recall --batch --json` process reading the queries from standard input.
Each independent process gets 800 tokens and two source reads. The batch
shares 6,400 tokens and 16 reads. The script checks query order, ranked
IDs, omissions, source state, authority and result section for every
response, including the SDK warmup. It times the independent calls first
with the index off and the batch first with it on.

| Hybrid index | Eight CLI calls | One batch | Speedup | Peak RSS, eight calls | Peak RSS, batch |
| --- | ---: | ---: | ---: | ---: | ---: |
| Off | 23.338 s | 3.128 s | 7.46× | 39.2 MiB | 39.0 MiB |
| On | 23.314 s | 3.137 s | 7.43× | 39.4 MiB | 38.8 MiB |

Wall time includes CLI startup and output collection. Each timed group
has a fresh supervisor. Peak RSS is the largest resident set reported
for any child in that group by Linux `getrusage(RUSAGE_CHILDREN)`.
Supervisor startup, store generation and result validation are excluded.

This was one sample per group on the same Linux host and software versions
as the 10,000-record comparison, on 2026-12-12 UTC. The frozen source tree
included work in progress on top of
`35dc68601a4297f1e551b40b4f6401efff40f63b`.

| SHA-256 | Digest |
| --- | --- |
| Kernel | `c569ba9f8d83435e7962418611d26426034f4560d580fb271837db9b9c3e2635` |
| Batch script | `776896a602cc186ee0e32d80790a3e8e2716a50f588fe751aa332a70be6b5a76` |
| Store generator | `942111d284b96ec1a792903b2296d83b092174c74b3c391da8eacb62c292ba68` |

Batching shares one eligibility scan and one process startup. This small
exact-term workload cannot isolate their individual costs, establish an
index speed advantage or predict ranking on natural-language queries.
Results can differ under tighter shared budgets or if the store changes
between independent calls. This comparison has no release budget.
