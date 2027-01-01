---
schema_version: 1
id: queue-batch-mode-rejected
type: episodic
mode: value
subject: project/infra/upload-worker/queue-batch-mode
claim: >-
  On 2026-10-12 we tried batch mode in the upload worker's queue client and
  rejected it. It marked messages as handled before the upload finished, so a
  restart lost files.
stance: asserted
event_stage: done
scope:
  level: project
  name: infra
status: active
valid_from: "2026-10-12"
valid_to: null
recorded_at: "2026-10-12T16:20:00Z"
sources:
  - ref: "docs/trials/queue-batch-mode.md"
    authority: agent_report
    observed_at: "2026-10-12T16:18:00Z"
    select:
      kind: heading
      heading: "Result"
    sha256: "3e8c1a5f7092b4d6e8fa1c3b5d7f90213456789abcdef0123456789abcdef012"
  - ref: "worker/package.json"
    authority: agent_report
    observed_at: "2026-10-12T16:18:00Z"
    select:
      kind: json_path
      path: "$.dependencies.acme-queue"
    sha256: "a90b7c6d5e4f30211203f4e5d6c7b8a99a8b7c6d5e4f302112033f4e5d6c7b8a"
authority: agent_report
invalidated_if:
  - kind: source_changed
    detail: The queue client is upgraded. Try batch mode again on the new version.
    ref: "worker/package.json"
  - kind: event
    detail: Uploads become safe to repeat, so losing track of one no longer loses a file.
review:
  volatility: slow
  consequence: medium
  next_review: "2026-12-11"
retrieval:
  importance: 3
  hot: false
entities:
  - upload worker
created_by:
  runtime: claude-code
  run_id: 2026-10-12-b
  principal: owner
---

An approach that was tried and rejected. The code does not show it: the
worker runs without batch mode, and nothing there says why.

**What it says.** What was tried, where, when, and why it failed. It does not
say "never use batch mode". That would outlive its reason.

**What reopens it.** The reason belongs to one version of the client, so the
second source is the line that pins it. Once that line changes, recall says
the source changed, and the reader knows to check again before relying on the
old result. It also reopens if uploads become safe to repeat. Nothing in a
file shows that, so it is an event for a person to notice.

**Evidence.** The first source is the written result of the trial. Without
one, cite the session where it happened, and expect recall to say it cannot
check the claim.
