"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { plan } = require("../dist_tag.js");

const ALPHAS = ["0.0.0-stage", "0.1.0-alpha.1"];

test("a prerelease is latest until there is a full release", () => {
  assert.deepEqual(plan("0.1.0-alpha.2", ALPHAS), { published: false, distTag: "latest" });
  assert.deepEqual(plan("0.1.0-alpha.2", "0.1.0-alpha.1"), { published: false, distTag: "latest" });
});

test("after a full release, a prerelease is next", () => {
  assert.deepEqual(plan("0.2.0-beta.1", [...ALPHAS, "0.1.0"]), { published: false, distTag: "next" });
});

test("a full release is latest", () => {
  assert.deepEqual(plan("0.1.0", ALPHAS), { published: false, distTag: "latest" });
  assert.deepEqual(plan("0.2.0", [...ALPHAS, "0.1.0"]), { published: false, distTag: "latest" });
});

test("a version npm already has is not published again", () => {
  assert.equal(plan("0.1.0-alpha.1", ALPHAS).published, true);
});

test("an error from npm stops the release", () => {
  assert.throws(() => plan("0.1.0", { error: { code: "E404" } }));
  assert.throws(() => plan("0.1.0", []));
});
