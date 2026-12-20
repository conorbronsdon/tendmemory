# Remember a value from JSON or YAML

Use a `json_path` selector when a claim depends on one setting or part of
a document. A change to another setting can leave the memory verified.
Changing the selected value from the boolean `true` to the string `"true"`
counts as a change, even though both display as `true`.

## Try a type change

Start in a new directory outside a Git checkout with
[`tendmem` installed](../README.md#try-it-in-a-minute). In a POSIX shell, create
a project and a separate memory store.

```sh
mkdir project
printf '%s\n' '{"enabled":true}' > project/config.json
tendmem init memory --source-root ../project
tendmem --store memory capture --subject config/feature \
  --claim 'The enabled flag is the boolean true.' \
  --source config.json --select '{"kind":"json_path","path":"$.enabled"}' \
  --quote true --invalidated-if 'source_changed:The enabled flag changes.'
tendmem --store memory check --json
```

The first check reports `verified`. Now add quotes around the value in JSON.

```sh
printf '%s\n' '{"enabled":"true"}' > project/config.json
tendmem --store memory check --json
```

The check reports `source changed` with the reason
`same display text, different value type (now string)`. Inspect how the
application uses that field before relying on the claim. A source change
alone cannot tell you whether the application still treats the flag as enabled.

## Choose a selector and quote

Start at `$`. Follow keys with `.name` or `["key with spaces"]` and use
zero-based indexes such as `[0]` for array entries. Choose one value.
Wildcards, ambiguous paths and duplicate keys in the selected object
cannot produce a unique selection. A locator ending in `.yaml` or `.yml`
uses YAML parsing. Other locators use JSON.

The optional quote is the **display text** of that value. A string is
decoded. Other values display as compact JSON with sorted keys and
non-ASCII characters escaped. When the type matters, name it in the claim.

| File content | Path | Display text | Selected type |
| --- | --- | --- | --- |
| `{"ports":[443]}` | `$.ports[0]` | `443` | Number |
| `{"ports":["443"]}` | `$.ports[0]` | `443` | String |
| `{"b":2, "a":1}` | `$` | `{"a":1,"b":2}` | Object |
| YAML `enabled: yes` | `$.enabled` | `true` | Boolean |
| YAML `enabled: "true"` | `$.enabled` | `true` | String |

Capture reads the selected value directly. Its digest distinguishes
non-strings from strings with the same display text. The quote alone
cannot establish type. For exact byte rules, see
[the spec](SPEC.md#structured-selections-and-type-changes).

## Upgrade an existing store

Older versions hashed only the display text. The old digest for `true`
could come from either type. Reading today's file cannot recover which
one was originally selected. There is no automatic rewrite or record
version change. Ordinary strings such as `pending` and plain text selectors
keep their previous digests.

1. Run `tendmem check --json` from the store directory. This checks local
   sources by default. Inspect each entry in `sources`, since a change
   elsewhere can determine the record's overall state.
2. Look for `legacy digest has no value type`. That source has a failed
   check. Matching text is **unverifiable** and cannot establish a change
   or authorize renewal. A different display digest can still establish
   a change.
3. Inspect the original source revision if available, then check the
   current value and type. Leave an uncertain claim unverified. Never
   replace the stored digest by hand or infer the old type from a quote.
4. If the current value and type support the existing claim, run
   `tendmem bind-json ID` to preview a [reviewed source amendment](BIND_JSON.md).
   Each binding takes a separate proposal, a person confirming the exact
   source and type, and an apply. It never renews the record.
5. If you decide to withdraw the old claim, propose
   `tendmem retract ID --withdrawn --reason 'REASON'` with your own reason.
   Inspect the [proposal](REVIEW.md) with `tendmem review RUN`. A person
   must accept it with their own statement before
   `tendmem apply RUN --confirm REVIEW_SHA256` can retire the record.
   Check the apply result before capturing a new, precise claim with
   fresh evidence. The store blocks recapture of a retracted claim.
6. For an affected pending [inbox draft](INBOX.md), review its status,
   decline the stale draft and capture a fresh one if warranted.
   Run `tendmem check --json` again after replacement.
