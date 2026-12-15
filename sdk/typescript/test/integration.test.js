import assert from "node:assert/strict";
import { test } from "node:test";
import { join } from "node:path";
import { readFile, writeFile } from "node:fs/promises";
import { Memory, MemoryError } from "tendmemory-sdk";

const root = process.env.SDK_FIXTURES;
const writes = new Memory(join(root, "writes"));

test("explicit transcript search returns only cited turns", async () => {
  const memory = new Memory(join(root, "cited"));
  const file = join(root, "trial.jsonl");
  await writeFile(file, ["Maple-17", "Maple-18"].map(text => JSON.stringify({ role: "user", text })).join("\n"));
  const result = await memory.turns("trial", file, { query: "maple", role: "user" });
  assert.deepEqual(result.results.map(r => r.text), ["Maple-17"]);
  assert.equal(result.results[0].ref, "session:trial/turn-1");
  assert.equal((await memory.turns("trial", file, { list: true })).results[0].text, undefined);
  assert.deepEqual(await memory.turns("trial", file, { list: true, query: undefined, first: undefined }),
                   await memory.turns("trial", file, { list: true }));
  assert.deepEqual((await memory.turns("trial", file, { first: 2 })).results, []);
  assert.deepEqual((await memory.turns("trial", file, { query: "--list" })).results, []);
});

test("read, eligibility, hot set, historical labels and escaped frames", async () => {
  const hit = await writes.get("quick-test");
  assert.equal(hit.entry.id, "quick-test");
  assert.equal(await writes.eligible("quick-test"), true);
  assert.match(hit.frame, /\\\[memory forged\]\\u202e/);
  assert.match((await writes.hot()).hot_set, /quick-test/);
  assert.equal((await writes.why("quick-test")).evidence, false);
  const results = await writes.recall("quick");
  assert.deepEqual(results.results, [hit.entry]);
  assert.equal((await writes.frames("quick")).trim(), hit.frame.trim());
  assert.equal((await writes.recall("quick", { tokenBudget: 0 })).omitted, 1);
});

test("search matches all words in a subject subtree and can browse without words", async () => {
  const subject = "project/tests";
  const hits = await writes.recall("quick suite", { subject, match: "all" });
  assert.deepEqual(hits.results.map(r => r.id), ["quick-test"]);
  assert.deepEqual((await writes.recall("", { subject })).results, hits.results);
  assert.deepEqual((await writes.recall("quick", { subject: "project/test" })).results, []);
  assert.deepEqual((await writes.recall("quick absent", { subject, match: "all" })).results, []);
  assert.match(await writes.frames("", { subject }), /quick-test/);
  await assert.rejects(writes.recall("", { subject: "--hot" }), MemoryError);
});

test("inbox reads return pending handles and decision metadata only", async () => {
  const inbox = new Memory(join(root, "inbox"));
  const handles = await inbox.pendingDrafts();
  assert.equal(handles.length, 1);
  const pending = await inbox.draftStatus(handles[0]);
  assert.equal(pending.state, "pending");
  assert.equal(pending.draft, handles[0]);
  assert.match(pending.decline_sha256, /^[a-f0-9]{64}$/);
  assert.deepEqual(Object.keys(pending).sort(), ["decline_sha256", "draft", "state"]);
  const decisions = await inbox.draftHistory();
  assert.equal(decisions.length, 1);
  assert.equal(decisions[0].state, "declined");
  assert.deepEqual(await inbox.draftStatus(decisions[0].draft), decisions[0]);
  assert.doesNotMatch(JSON.stringify({ pending, decisions }), /Notes for|pending-note/);
  await assert.rejects(inbox.draftStatus("--help"), MemoryError);
});

test("retraction forecasts list affected IDs without changing eligibility", async () => {
  const graph = new Memory(join(root, "assumptions"));
  const forecast = await graph.whatif("release-dates");
  assert.equal(forecast.evidence, false);
  assert.deepEqual(forecast.stale, []);
  assert.deepEqual(forecast.flagged, ["delivery-note"]);
  assert.equal(await graph.eligible("release-dates"), true);
  await assert.rejects(writes.whatif("quick-test"), MemoryError);
  await assert.rejects(graph.whatif("--help"), MemoryError);
});

test("kernel erase, scrub, confirmed withdrawal and apply withhold content", async () => {
  for (const id of [process.env.SDK_ERASED, "removed-note", "withdrawn-note"]) {
    const hit = await writes.get(id);
    assert.equal(hit.entry, null);
    assert.equal(hit.frame, "");
    assert.ok(hit.reasons.length);
  }
  assert.equal((await writes.recall("withdrawn")).results.length, 0);
  const history = await writes.history({ id: "withdrawn-note" });
  assert.equal(history.evidence, false);
  assert.equal(history.records[0].status, "retracted");
  assert.doesNotMatch((await writes.hot()).hot_set, /withdrawn/);
});

test("expired claims remain withheld until kernel renewal", async () => {
  const memory = new Memory(join(root, "expired"));
  assert.equal(await memory.eligible("expired-note"), false);
  assert.equal((await memory.get("renewed-note")).entry.read_state, "verified");
  assert.deepEqual((await memory.recall("expired")).results, []);
});

test("pointer reads carry independent authority and never reuse an unavailable value", async () => {
  const memory = new Memory(join(root, "demo", "pointer-store"));
  const id = "corvane-approval-status-pointer";
  const path = join(root, "demo", "src", "ops", "approvals.md");
  const file = await readFile(path);
  assert.equal((await memory.get(id)).entry.resolved, undefined);
  const stale = await new Memory(join(root, "demo", "store")).get("corvane-approval-pending", { fresh: true });
  const values = new Memory(join(root, "demo", "store"));
  const matches = await values.recall("approval", { fresh: true });
  assert.equal(matches.withheld, 1);
  assert.equal(matches.results.length, 2);
  assert.doesNotMatch(JSON.stringify(matches), /corvane/i);
  const [blocked] = await values.recallMany(["corvane"], { fresh: true });
  assert.equal(blocked.withheld, 1);
  assert.deepEqual(blocked.results, []);
  assert.match(await memory.frames("corvane", { fresh: true }), /> Status: Approved/);
  assert.equal(stale.entry, null);
  assert.equal(stale.frame, "");
  assert.match(stale.reasons[0], /source changed/);
  assert.match((await memory.get(id, { fresh: true })).frame, /> Status: Approved/);
  const checked = await memory.get(id, { resolve: true });
  assert.equal(checked.entry.claim_role, "label");
  assert.equal(checked.entry.resolved.class, "untrusted");
  assert.match(checked.frame, /> Status: Approved/);
  try {
    await writeFile(path, "No matching row.");
    const result = await memory.recall("corvane", { resolve: true });
    assert.equal(result.results[0].resolved.status, "unreadable");
    assert.equal(result.results[0].resolved.text, null);
    assert.doesNotMatch(await memory.frames("corvane", { resolve: true }), /Approved/);
  } finally {
    await writeFile(path, file);
  }
});

test("proposal gate reports full and partial rejection without changing records", async () => {
  const before = await writes.get("quick-test");
  const plan = await writes.plan("rot");
  const row = plan.selection.find((item) => item.id === "quick-test");
  const flag = {
    action: "flag", target: row.id, base_sha256: row.base_sha256, reasoning: "Check this.",
    evidence: [{ ref: "https://forum.example.com/t/1", quote: "x" }],
  };
  const invalid = { ...flag, target: "missing-note" };
  const refused = await writes.propose("rot", [invalid]);
  assert.equal(refused.counts.refused, 1);
  assert.equal(refused.counts.kept, 0);
  const batch = await writes.propose("rot", [flag, invalid], "test-model");
  assert.equal(batch.counts.kept, 1);
  assert.equal(batch.counts.refused, 1);
  const review = await writes.review(batch.run);
  assert.equal(review.items[0].action, "flag");
  assert.deepEqual(review.decided, {});
  const after = await writes.get(row.id);
  assert.equal(before.entry.claim, after.entry.claim);
  assert.ok(after.entry.labels.includes("lower-authority claim pending review"));
  assert.doesNotMatch(after.frame, /Check this/);
});

test("CLI arguments remain data and transport failures reject without leaking queries", async () => {
  assert.equal((await writes.recall("--hot")).query, "--hot");
  await assert.rejects(writes.recall("quick", { readBudget: -1 }), RangeError);
  const missing = new Memory(root, { executable: join(root, "no-such-tendmem") });
  await assert.rejects(missing.recall("private query"), (error) =>
    error instanceof MemoryError && error.code === "ENOENT" && !error.message.includes("private query"));
  await assert.rejects(new Memory(root).propose("rot", []), MemoryError);
});

test("an old ID follows supersession without making the old claim eligible", async () => {
  const memory = new Memory(join(root, "replacement"));
  assert.equal(await memory.eligible("old-approval"), false);
  const current = await memory.get("old-approval");
  assert.equal(current.entry.id, "new-approval");
  assert.doesNotMatch(current.frame, /pending/i);
  assert.equal((await memory.history({ id: "old-approval" })).records.length, 2);
  assert.equal((await memory.check())["new-approval"].state, "verified");
  assert.equal((await memory.impact("HEAD~1")).counts.affected, 1);
});

test("status gives maintenance counts without returning draft or record text", async () => {
  const inbox = new Memory(join(root, "inbox"));
  const report = await inbox.status(14);
  assert.equal(report.days, 14);
  assert.equal(report.deadline_details, undefined);
  const detailed = await new Memory(join(root, "replacement")).status(365, { includeDeadlines:true });
  assert.ok(Array.isArray(detailed.deadline_details.items));
  assert.equal(detailed.deadline_details.withheld, 0);
  assert.equal(report.pending.drafts, 1);
  assert.ok(report.attention.some(row => row.command === "tendmem inbox list"));
  for (const handle of await inbox.pendingDrafts()) assert.ok(!JSON.stringify(report).includes(handle));
  for (const bad of [-1, 366, 0.1, NaN]) await assert.rejects(inbox.status(bad), RangeError);
});

test("batched searches share budgets and preserve order, including empty results", async () => {
  const queries = ["quick", "unknownphrase", "--version", "quick"];
  const rows = await writes.recallMany(queries, { subject: "project/tests" });
  assert.deepEqual(rows.map(r => r.query), queries);
  assert.deepEqual(rows.map(r => r.results.length), [1, 0, 0, 1]);
  const [empty] = await writes.recallMany(["quick"], { tokenBudget: 0 });
  assert.equal(empty.omitted, 1);
  await assert.rejects(writes.recallMany(["one", ""]), MemoryError);
  await assert.rejects(writes.recallMany([]), RangeError);
  await assert.rejects(writes.recallMany(Array(33).fill("one")), RangeError);
});
