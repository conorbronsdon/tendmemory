---
description: Turn tendmem capture off for the rest of this session
---

Turn memory capture off for the rest of this session, and check it:

```sh
tendmem session capture-off
```

```sh
tendmem session status
```

Codex gives every shell command the session's thread id in
`CODEX_THREAD_ID`; the switch records it in the store. Every later capture
is refused, whatever id the call carries or leaves out, until a person
deletes `.local/capture-off.json` in the store. Recall still works. There is no command to turn capture back
on in this session.
