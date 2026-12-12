import assert from "node:assert/strict";
import { test } from "node:test";
import { join } from "node:path";
import { readFile, writeFile } from "node:fs/promises";
import { Memory, MemoryError } from "tendmemory-sdk";

const root = process.env.SDK_FIXTURES;
const writes = new Memory(join(root, "writes"));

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
