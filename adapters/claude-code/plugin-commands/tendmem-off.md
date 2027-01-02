---
description: Turn tendmem capture off for this store until a person turns it back on
---

This stops capture in every session that uses this store, until a person
undoes it. If the user wants only this session to stop, do not run it. Capture
nothing, and tell them to start such a session with `TENDMEM_CAPTURE=off`.

Otherwise, turn capture off:

```sh
tendmem --runtime claude-code --store '${user_config.store}' session capture-off
```

```sh
tendmem --runtime claude-code --store '${user_config.store}' session status
```

Recall still works. Capture writes nothing, in this session and later ones,
until a person deletes `.local/capture-off.json` in the store. There is no
command to turn it back on, so do not look for one.
