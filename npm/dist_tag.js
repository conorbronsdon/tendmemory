// Prints the workflow outputs for publishing npm/package.json's version:
//   published=true|false   whether npm already has it
//   dist-tag=latest|next   next only for a prerelease once a full release is out
// Usage: node npm/dist_tag.js VERSIONS.json  (from `npm view tendmemory versions --json`)
"use strict";

function plan(version, listed) {
  const versions = [].concat(listed); // npm prints a lone version as a string
  if (!versions.length || versions.some((v) => typeof v !== "string")) {
    throw new Error("expected a list of published versions");
  }
  const pre = (v) => v.includes("-");
  const next = pre(version) && versions.some((v) => !pre(v));
  return { published: versions.includes(version), distTag: next ? "next" : "latest" };
}

module.exports = { plan };

if (require.main === module) {
  const listed = JSON.parse(require("node:fs").readFileSync(process.argv[2], "utf8"));
  const { published, distTag } = plan(require("./package.json").version, listed);
  console.log(`published=${published}\ndist-tag=${distTag}`);
}
