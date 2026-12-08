---
description: Turn tendmem capture off for the rest of this session
allowed-tools: Bash(tendmem session capture-off), Bash(tendmem session status)
---

Turn memory capture off for the rest of this session:

```sh
tendmem session capture-off
```

```sh
tendmem session status
```

Recall still works. Capture writes nothing until the session ends; a new
session starts with capture on. There is no command to turn it back on in
this session, so do not look for one.
