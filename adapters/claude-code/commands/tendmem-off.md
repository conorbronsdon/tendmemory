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

Recall still works. Capture writes nothing, in this session and later ones,
until a person deletes `.local/capture-off.json` in the store. There is no
command to turn it back on, so do not look for one.
