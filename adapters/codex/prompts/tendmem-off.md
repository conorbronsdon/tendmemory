---
description: Turn tendmem capture off for the rest of this session
---

Turn memory capture off for the rest of this session. Codex starts each
shell command fresh, so put `TENDMEM_CAPTURE=off` in front of every
`tendmem` call from now until the session ends, and check it:

```sh
TENDMEM_CAPTURE=off tendmem session status
```

Recall still works. Capture writes nothing while the variable is set. There
is no command to turn capture back on in this session.
