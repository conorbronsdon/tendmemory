"""An offline, read-only projection of a single proposal run.

Use the review loader, but never embed a run as JSON, render Markdown, open
a sidecar, or copy a decision's statements into an HTML file.
"""
from __future__ import annotations

from html import escape
import json

from jsonschema import Draft202012Validator

from . import gate, proposals, review, selectors
from .credentials import credential_findings, find_credentials
from .schema import RECORD_SCHEMA
from .store import StoreError, refuses_unfinished_restore
from .textsafe import visible


_SELECTOR = Draft202012Validator(RECORD_SCHEMA["$defs"]["selector"])

_HEAD = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Proposal review · tendmemory</title>
<style>
*{box-sizing:border-box}
body{margin:auto;padding:2rem 4%;max-width:72rem;background:#f6f7f3;color:#192f2a;
font:1rem/1.55 system-ui,sans-serif;overflow-wrap:anywhere}
header{border-bottom:1px solid #c9d4ce;padding-bottom:1rem}
h1{font:2.5rem Georgia,serif;margin:.35rem 0}
h2{font-size:1.25rem;margin:.3rem 0}
h3{font-size:1rem;margin:.75rem 0 .25rem}
p{margin:.35rem 0}
article{background:#fff;border:1px solid #d4ded7;border-radius:1rem;
margin:1.25rem 0;padding:clamp(.9rem,3vw,1.6rem)}
small,summary{color:#456157}
b{color:#14634d}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.7rem;margin:.8rem 0}
section{border-radius:.5rem;background:#f3f4f1;padding:1rem}
section+section{background:#e9f5ed}
section h3{margin:0 0 .4rem}
blockquote{border-left:3px solid #749483;padding:.2rem 1rem;margin:.4rem 0}
blockquote,code{white-space:pre-wrap;unicode-bidi:isolate}
code{font-size:.92em}
.warn{color:#864119;font-weight:600}
@media(max-width:42rem){.grid{grid-template-columns:1fr}}
@media print{body{background:white;padding:0}article{break-inside:avoid}}
</style></head><body>
<header><b>tendmemory</b> &nbsp; / &nbsp; Read-only snapshot
<h1>Proposal review</h1>
"""


def _text(value):
    # The CLI also escapes controls, but render() must be safe on its own.
    return escape(visible(value).encode("utf-8", "backslashreplace").decode("utf-8"))


def span_view(store, evidence):
    """`read_span` without the text the span was read from."""
    return read_span(store, evidence)[:2]


def read_span(store, evidence):
    """(status, span, text) for a selected local span, re-read now, and the
    source text of that one read. Both come back only when the span still
    matches the gated digest; status is one of unavailable, legacy, changed,
    quoted, withheld or match. Shared by the HTML viewer and the terminal
    review."""
    ref, selector = evidence["ref"], evidence.get("select")
    if not _SELECTOR.is_valid(selector) or not evidence.get("sha256") or "unverified" in evidence:
        return "unavailable", None, None
    root = store.source_root(remote_sources=False)
    if (gate.locate(store, ref)[0] != "ok" or root.link_problem(ref)
            or selectors.validate(selector)):
        return "unavailable", None, None
    read = root.read(ref)
    selected = selectors.select(read.text, selector, ref) if read.ok else None
    if not selected or not selected.ok:
        return "unavailable", None, None
    if selected.legacy_digest(evidence["sha256"]):
        return "legacy", None, None
    if (selected.sha256 != evidence["sha256"]
            or ("quote" in evidence and selected.span != evidence["quote"])):
        return "changed", None, None
    if "quote" in evidence:
        return "quoted", selected.span, read.text
    if selector.get("kind") == "whole" or len(selected.span) > 2000 or find_credentials(selected.span):
        # Withheld text still reports its size, never its content.
        return "withheld", selected.span, read.text
    return "match", selected.span, read.text


def _span(store, evidence):
    """Show a selected local span only if it still matches the gated digest."""
    status, span = span_view(store, evidence)
    if status == "unavailable":
        return "<p>Selected span unavailable.</p>"
    if status == "legacy":
        return '<p class="warn">Unverifiable. ' + _text(selectors.LEGACY_TYPE) + '.</p>'
    if status == "changed":
        return '<p class="warn">Source changed. Run the curator again before deciding.</p>'
    if status == "quoted":
        return "<p>The selected span matches the quote above.</p>"
    if status == "withheld":
        return "<p>Digest matches. Span text withheld.</p>"
    return f"<p>Selected span matches</p><blockquote>{_text(span)}</blockquote>"


def _evidence(store, evidence):
    lines = [f'<h3>Evidence · <code>{_text(evidence["ref"])}</code></h3>']
    if "unverified" in evidence:
        lines.append(f'<p class="warn">Unverified · {_text(evidence["unverified"])}</p>')
    else:
        lines.append(f'<small>{_text(evidence.get("authority", "Unclassified"))} · '
                     f'{_text(evidence.get("observed_at", "Read date unknown"))}</small>')
    if _SELECTOR.is_valid(evidence.get("select")):
        lines.append(f'<p>Selector · <code>{_text(selectors.describe(evidence["select"]))}</code></p>')
    if "quote" in evidence:
        lines.append(f'<p>Saved quote</p><blockquote>{_text(evidence["quote"])}</blockquote>')
    # The proposal loader checks that a selector is an object. Its fields
    # may still be invalid, or a local source may have disappeared.
    try:
        lines.append(_span(store, evidence))
    except (OSError, ValueError, RuntimeError):
        lines.append("<p>Selected span unavailable.</p>")
    return "".join(lines)


def _after(item, records):
    """Summarize the intended change. Only apply assigns final IDs and dates."""
    action = item["action"]
    if "report_for" in item:
        return "Accept to close the reported conflict without changing either record."
    if action == "flag":
        return "A flag leaves memory unchanged. A person can acknowledge or resolve it."
    if action == "confirm":
        return "Keep this claim and renew its review date."
    if action == "amend" and "demote_hot" in item:
        return "Remove the startup line. Keep the claim, sources and review date."
    if action == "amend" and "promote_hot" in item:
        return "Add a startup line. Keep the claim, sources and review date."
    if action == "amend" and "bind_json" in item:
        from .bind_json import summary

        return _text(summary(item))
    if action == "amend" and "depends_on" in item:
        return _text(review.dependency_preview(records[item["target"]], item))
    if action == "amend":
        return "Keep this claim and update its sources using the evidence below." + "".join(
            f" <code>{_text(old)}</code> is gone, so <code>{_text(new)}</code> replaces it."
            for old, new in review.moves_notice(item))
    if action == "retract":
        return f'Retract this claim ({_text(item["kind"])}).'
    if action == "merge":
        rid = item["survivor"]
        return f'Merge into <code>{_text(rid)}</code><blockquote>{_text(records[rid]["claim"])}</blockquote>'
    if action == "down_weight":
        return f'Keep this claim with a retrieval weight factor of {_text(item["factor"])}.'
    successor = item["successor"]
    result = f'<blockquote>{_text(successor["claim"])}</blockquote>'
    if "pointer" in successor:
        result += f'<code>{_text(json.dumps(successor["pointer"], sort_keys=True))}</code>'
    if successor.get("body"):
        result += f'<blockquote>{_text(successor["body"])}</blockquote>'
    for field, label in (("valid_to", "Previous claim ends"), ("valid_from", "Successor starts")):
        if field in item:
            result += f'<p>{label} · {_text(item[field])}</p>'
    return result


def _item(store, item, decision, ancestors):
    withheld = ('<article><h2>Preview withheld</h2><p>The record changed, is unavailable, '
                'or contains protected content.</p></article>')
    if credential_findings(item) or find_credentials(json.dumps(item)):
        return withheld
    if item["action"] == "add":
        return _add_item(store, item, decision)
    refs = [(item["target"], item["base_sha256"])]
    refs.extend((c["id"], c["sha256"]) for c in item.get("cites", []))
    proposed = item.get("original", item)
    if "survivor" in proposed:
        refs.append((proposed["survivor"], proposed["survivor_sha256"]))
    records = {}
    for rid, digest in refs:
        record = review.preview_record(store, rid, digest)
        if not record:
            return withheld
        records[rid] = record
    before = records[item["target"]]
    lines = [
        f'<article><small>{_text(item["id"])} · Tier {_text(item["review_tier"])} · '
        f'{_text(item["origin"])}</small>',
        f'<h2>{_text(item["action"].replace("_", " ").capitalize())} · '
        f'<code>{_text(item["target"])}</code></h2>',
        f'<b>{_text(decision or "Open")}</b>',
    ]
    warning = review.delivery_warning(store, proposed, before, ancestors=ancestors)
    if warning:
        lines.append(f'<p><strong>{_text(warning)}</strong></p>')
    if item.get("downgraded_from"):
        lines.append(f'<p>The gate changed {_text(item["downgraded_from"])} into a flag.</p>')
    if item.get("held_for_person") and not decision:
        lines.append("<p>A person must supply a statement to accept this change.</p>")
    if item.get("confidence"):
        lines.append(f'<p>Curator confidence · {_text(item["confidence"])}</p>')
    lines.append(f'<div class="grid"><section><h3>Before</h3><blockquote>{_text(before["claim"])}</blockquote>'
                 f'<small>{_text(before["subject"])}</small></section>'
                 f'<section><h3>Proposed result</h3>{_after(proposed, records)}</section></div>')
    lines += _claim_note(store, item)
    for was, around_then, now, around_now in ([] if decision else review.moved_text(store, item)):
        lines.append('<div class="grid">' + "".join(
            f'<section><h3>{label} · {_text(place)}</h3><blockquote>{_text(chr(10).join(around))}</blockquote></section>'
            for label, place, around in (("Around it before", was, around_then), ("Around it now", now, around_now)))
            + "</div>")
    for cite in item.get("cites", []):
        rid = cite["id"]
        if rid != item["target"]:
            lines.append(f'<p>Cited record · <code>{_text(rid)}</code></p>'
                         f'<blockquote>{_text(records[rid]["claim"])}</blockquote>')
    for key in ("reasoning", "reason"):
        if item.get(key):
            lines.append(f'<h3>Rationale · not evidence</h3><blockquote>{_text(item[key])}</blockquote>')
    for reason in item.get("gate", []):
        lines.append(f'<p>Gate · {_text(reason)}</p>')
    for evidence in item["evidence"]:
        lines.append(_evidence(store, evidence))
    if not item["evidence"]:
        lines.append("<p>No source evidence attached.</p>")
    return "".join(lines) + "</article>"


def _claim_note(store, item) -> list:
    detail = review.claim_note(store, item)
    return [f'<p><strong>Check · {_text(detail)}</strong></p>'] if detail else []


def _add_item(store, item, decision):
    """A pattern curator's new record: nothing before it, the proposed
    subject and claim, and the spans it rests on."""
    payload = item["record"]
    lines = [
        f'<article><small>{_text(item["id"])} · Tier {_text(item["review_tier"])} · '
        f'{_text(item["origin"])}</small>',
        f'<h2>Add · <code>{_text(item["target"])}</code></h2>',
        f'<b>{_text(decision or "Open")}</b>',
    ]
    if item.get("confidence"):
        lines.append(f'<p>Curator confidence · {_text(item["confidence"])}</p>')
    lines.append(f'<div class="grid"><section><h3>Before</h3><p>When curated, no record held this subject.</p></section>'
                 f'<section><h3>Proposed result</h3><blockquote>{_text(payload["claim"])}</blockquote>'
                 f'<small>{_text(payload["subject"])} · {_text(payload.get("type", "semantic"))}</small>'
                 f'</section></div>')
    lines += _claim_note(store, item)
    if item.get("reasoning"):
        lines.append(f'<h3>Rationale · not evidence</h3><blockquote>{_text(item["reasoning"])}</blockquote>')
    for evidence in item["evidence"]:
        lines.append(_evidence(store, evidence))
    return "".join(lines) + "</article>"


@refuses_unfinished_restore
def render(store, run: str) -> str:
    """Render one run as a standalone document without making any decision."""
    if store.config_warning or not store.config["modules"].get("ui"):
        raise StoreError("HTML review requires a valid configuration with modules.ui enabled")
    if not proposals.RUN_RE.fullmatch(run):
        raise StoreError("not a run id")
    directory = proposals.run_dir(store, run)
    if (not proposals.plain_file(store, directory / "proposals.json")
            or any(not proposals.plain_file(store, p) for _, p in proposals.decision_files(store, run))):
        raise StoreError("HTML review requires ordinary proposal and decision files")
    data = review.show(store, run, fmt="json")
    items, decisions = data["items"], data["decided"]
    pending = sum(item["id"] not in decisions for item in items)
    lines = [_HEAD, f'<code>{_text(run)}</code>',
             f'<p>{_text(data["curator"])} · {pending} open · {len(items) - pending} decided · '
             f'{len(data["rejected"])} rejected by the gate</p></header>']
    if not items:
        lines.append("<h2>No proposals to review</h2>")
    ancestors = review.startup_ancestors(store, [i.get("original", i) for i in items])
    for item in items:
        lines.append(_item(store, item, decisions.get(item["id"]), ancestors))
    lines.append(f'<footer><p>Review the current run with <code>tendmem review {_text(run)} '
                 '--format diff</code> before recording a decision in the terminal. '
                 'A separate apply step checks the evidence again.</p></footer></body></html>\n')
    return "\n".join(lines)
