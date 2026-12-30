---
description: Turn tendmem capture off for the rest of this session
---

Turn memory capture off for the rest of this session:

```sh
tendmem --runtime claude-code --store "${user_config.store}" session capture-off
```

```sh
tendmem --runtime claude-code --store "${user_config.store}" session status
```

Recall still works. Capture writes nothing, in this session and later ones,
until a person deletes `.local/capture-off.json` in the store. There is no
command to turn it back on, so do not look for one.
