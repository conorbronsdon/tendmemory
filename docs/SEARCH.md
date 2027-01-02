# Find a memory

To find the original wording behind a citation, use [turns](TURNS.md).

Try these searches in a fresh demo directory. The demo changes the
approvals register after capture, so check the read state on each result.

```sh
tendmem init --demo search-demo
tendmem --store search-demo/store recall approval
tendmem --store search-demo/store recall --match all corvane approval
tendmem --store search-demo/store recall --subject vendor/corvane-hosting
tendmem --store search-demo/pointer-store recall --subject vendor --resolve corvane
```

The first search finds all three vendors. The second requires both words
in the same memory. The third browses one vendor's records, even if you
don't know the words in a claim. The last reads the current approval from
the pointer's source. Keep the source frame and its trust label with the
answer.

## Search with current evidence

```sh
tendmem --store search-demo/store recall --fresh corvane
tendmem --store search-demo/store recall --fresh --json approval
tendmem --store search-demo/pointer-store recall --fresh corvane
```

The first search withholds the old claim. The second returns the two
other vendors and reports one withheld match. Neither vendor answers a
question about Corvane. The third reads the updated row, with its own
trust label. Freshness alone grants no authority to act.

Use `fresh=True` in Python or `fresh: true` in TypeScript and MCP.
The checks below apply to each eligible match in rank order.
Search still succeeds with zero results. With `--fresh`, JSON adds
`withheld` for unverified matches, including unreadable pointers,
changed assumptions and matches left unchecked when source reads run out. Text warns before showing any remaining matches.
`omitted` counts the matches that did not fit the token budget. If either count is positive, treat the search as partial.
Check the exact subject or ask before acting. The session hot set
does not support `--fresh`.

## Check a value just before acting

Suppose a reminder depends on approval still being pending. Search for
the record, then check its ID immediately before drafting. In the demo
the first command exits with code 3 because the register changed. The
second reads the current row through a pointer in the other demo store.

```sh
tendmem --store search-demo/store get corvane-approval-pending --fresh
tendmem --store search-demo/pointer-store get corvane-approval-status-pointer --fresh
```

`get --fresh` follows eligible successors and checks the resulting record
on this call. It requires a verified read state. A stored value needs
a matching selection for **every direct source**. A session quote alone
cannot establish that a fact still holds. For a pointer, at least one
source must be checkable and every checkable source must match. These
sources can differ from the target, which must also resolve on this call.
The pointer may also cite the session that identified the register.
When dependency tracking is on, a known changed assumption withholds the
result.

On failure, `--json` returns a null entry, an empty frame and reasons.
Stop and consult the source or ask the user. Never substitute a previous
successful read. Ordinary recall and framed lookups still show a changed claim
with a warning for inspection and correction.

A match establishes that selected evidence still matches its digest.
It cannot prove the claim follows from that evidence, check every parent
source, grant permission or prevent a change after the read. Check the
effective authority, review flags and any resolved source's own class.

## Choose how much to match

| Goal | Example |
| --- | --- |
| Find any of the words | `recall migration approval` |
| Require every word, in any order | `recall --match all migration approval` |
| Browse a subject and its descendants | `recall --subject vendor` |
| Require both the subtree and the words | `recall --subject vendor --match all corvane approval` |
| Find the memories that cite a file | `recall --path ops/approvals.md` |
| Get structured results | `recall --json --subject vendor approval` |

A subject filter matches whole path segments. For example,
`--subject vendor/acme` includes `vendor/acme/billing` and excludes
`vendor/acme-hosting`. Case and one trailing slash are optional.
Use a valid subject path without wildcards. A path typed as a search
query, such as `recall vendor/acme`, gives subjects beginning with that
text a ranking bonus and can also return other word matches.

`--path` keeps only memories with a source or pointer in that exact file.
Run it before you edit a file to see what depends on it. Give the path from
the source root, as the memory cites it, or as an absolute path. It combines
with words and `--subject`, and does not match folders or wildcards.
A memory that cites the file under an old name is not found by the new one.

Search checks the **subject, entities and claim** of each eligible memory.
Words can match across those fields. A pointer's claim is its label.
Resolving it reads the source after ranking, so words that appear only in
the live answer won't find the pointer.

Words are runs of letters and numbers, including attached combining marks.
Dashes, slashes and underscores split words. Matching ignores case and
recognizes equivalent Unicode spellings. A search for `STRASSE` finds
`Straße` and `café` keeps its accent.

Plurals and the endings `-ed` and `-ing` match in either direction, so
`approvals` finds "approval" and `approved` finds "approve". `approval` and
`approve` are different words, and neither finds the other. Words with
accents must match whole.

Chinese, Japanese and Korean text is matched by overlapping pairs of
characters, because words often run together. `東京` finds `東京都`. So
does `京都`, which is a different place: pairs can match across a word
boundary, so read the claim. A one-character query finds that character
anywhere in such text. With `--match all`, every pair in the query must
appear. Thai, Lao and Khmer text still has to match whole.

With the default `--match any`, filler such as "who", "should" and "the" is
left out of the search, unless the query has nothing else. `--match all`
requires every word you type, so leave filler out.

## Ask in other words

**Search matches words, not meaning.** "Who looks after web hosting?" cannot
find "Corvane runs the production servers", because the two share no word.
Put the question's words and a few likely alternatives in one search.

```sh
tendmem --store search-demo/store recall supplier hosting vendor contract approval
```

A memory that matches more of the words ranks higher. Next to words about
the topic, extra words that match nothing do no harm. With `--match all`, they would rule every memory
out. An agent can add the alternatives itself, and the
[adapter instructions](../adapters/README.md) tell it to.

## Search a batch

Send one UTF-8 JSON array on standard input. This example searches the
demo store, then browses the vendor subtree in the third result.

```sh
printf '%s\n' '["corvane approval","migration",""]' |
  tendmem --store search-demo/store recall --batch --json \
    --subject vendor --match all --budget 2400 --read-budget 10
```

Use `--batch` with `--json` and omit positional words and `--hot`. Supply
1 to 32 strings of up to 4,096 characters each, with a maximum input size
of 2 MiB. An empty string browses the supplied `--subject`. A blank or
punctuation-only string is invalid. An invalid query rejects the entire
list before search.

The kernel checks eligibility once. Each query uses the same `--subject`,
`--match`, `--fresh` and `--resolve` options. The JSON array preserves order, duplicate
queries and empty results. Each element contains the original `query`,
its `results` array, an `omitted` count, its allocated `token_budget` and
the `reads_left` after that query. With `--fresh`, each element also
includes `withheld`, even when zero.

With dependency tracking enabled, fresh search checks direct assumptions
against changes it observes in non-sensitive records read during the call,
even in later queries. It does not fetch a dependency that the search did
not match. When one was not read, or its source could not be confirmed, the
memory is still shown, labelled **depends on a record not checked**. Look up
what it depends on before you act. Removing a dependent
frame at the end of the batch does not redistribute its budget.

**Both budgets cover the full batch.** Each query gets an equal share of
the remaining tokens, rounded down. If the first query uses only 200 of
its 800 tokens in this example, the second gets 1,100 of the 2,200 left.
Source checks and pointer resolutions spend the read budget in request
order. A check can spend a read even when the final frame does not fit.
Put priority questions first or run separate calls for separate budgets.
With [read receipts](READ_RECEIPTS.md) enabled, a repeated result can
produce a receipt for each time the frame was served.

## Read the results

When a stored value's source did not match, the frame names the file, the
place in it and what this read found, such as `Changed source: ops/approvals.md,
table row Vendor = "Acme" (the selected span differs from the stored digest)`
or `Could not check: ... (file not found)`. It names up to three sources. JSON
lists them all under `unmatched_sources`. The source's current text is not
shown. Open the file, or run `tendmem why ID`.

By default, each distinct matching word scores 2 points, plus 1 if it is in
the subject. A slash-containing query that prefixes the subject adds 10.
Repeating a word never adds points. Ties use down-weight,
hot status and importance. If records are still level, the one matching
longer query words comes first: for `last database change`, a match on
"database" goes ahead of a match on "last". Record ID settles the rest.
Browsing a subtree gives every match the same score. Untrusted records
always follow the others within each result.

To favor complete entity names and contiguous phrases, enable the
[temporary search index](INDEX.md) with
`tendmem --store PATH config set modules.hybrid-index on`. Its date and
event-stage cues break ties between matches. Both single and batch calls
use this setting. A batch builds the index once and discards it after the
call. No model or extra package is needed.

Recall fills `--budget` (default 2,000 estimated tokens) in rank order. A
memory too long for what is left is skipped, and shorter ones after it are
still tried. `omitted` counts every match left out. `skipped` counts those
that rank above a memory you were shown, so the first result may not be the
best match. Once something is skipped, a tenth of the budget is kept for
naming what was left out: `omitted_matches` gives the ID, subject and read
state of as many as fit. Look one up by its ID, narrow the search or raise
the budget.

A match whose claim alone is too long is left out before its source is read,
and recall stops checking after three checked matches did not fit. These say
`not checked`. With `--fresh`, a memory that another one depends on is still
checked, so a change to it withholds the dependent one.
`--read-budget` (default 10) limits source reads separately. A match may
still have an unverifiable or changed source. Read its label before relying
on the claim.

Search runs locally through normal eligibility checks. Locked sensitive
records and expired memories contribute no hits or omitted counts. An
unlocked local store can return sensitive records. Treat query arguments,
terminal output and JSON as private. For the same filters in code, see the
[Python SDK](PYTHON.md) and [TypeScript SDK](../sdk/typescript/README.md).
