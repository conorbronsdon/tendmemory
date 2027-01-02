---
description: Propose tendmem memory captures at session close
---

Session close for tendmem memory.

1. Check that capture is on for this session:

   ```sh
   tendmem --runtime claude-code --store '${user_config.store}' session status
   ```

   If it says capture is off, stop here and capture nothing.

2. Ask one question of the session: was there a point where a memory would
   have prevented a mistake or a wasted step? Do not propose anything the
   repository already records, anything that only mattered in this session,
   or a conclusion from a single unverified observation. Propose at most a
   few records to the user, each with its claim, a subject such as
   `project/area/topic`, and the source it rests on: a file and selector in
   the working tree where one exists, otherwise this session's turn.
   An approach the session tried and rejected counts, if the code does not
   show it. Say what was tried, where, and why it failed, never a bare
   "don't".

3. Before proposing one, check it is not already held:

   ```sh
   tendmem --runtime claude-code --store '${user_config.store}' recall SUBJECT
   ```

4. For each record the user confirms, capture it:

   ```sh
   tendmem --runtime claude-code --store '${user_config.store}' capture --claim "CLAIM" --subject "SUBJECT" --source "SOURCE" --invalidated-if "event:CONDITION"
   ```

   CONDITION is what would make the claim false, such as
   `event:The make target is renamed`; the standard profile needs one. For a
   rejected approach, CONDITION is what would reopen the question. If the
   reason depends on a version or setting, also add, before the other source,
   `--source "FILE" --select '{"kind": "json_path", "path": "$.KEY"}' --invalidated-if "source_changed:WHAT CHANGES"`,
   with a selector for that line. An upgrade then shows at recall. When
   SOURCE is a file, always add a selector for the part that supports the
   claim, such as `--select '{"kind": "heading", "heading": "Status"}'`.
   Without one, tendmem cannot tell when the file changes. Add
   `--quote "QUOTE"` after a source to quote it. Use `--external-source` for
   anything that came from a web page, another party's tool or another agent.

The session hook hands the kernel this session's transcript, so a claim
that restates a page the session read is stamped `untrusted`. If the hook
said at the start that later calls do not carry the transcript, add the
options it gave to every capture. If capture is
refused, show the user the reason; do not rephrase the claim to get around
it.
