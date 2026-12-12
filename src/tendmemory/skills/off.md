---
name: tendmem-off
description: Disable capture for this store when the user explicitly requests it.
disable-model-invocation: true
---

Require an explicit user request for the intended TENDMEM_STORE. Explain
that the switch affects all sessions using that store and persists until
a person removes the marker. If only one session should be affected, stop
and suggest launching that session with TENDMEM_CAPTURE=off instead.

```sh
tendmem --runtime RUNTIME_NAME session capture-off
```

```sh
tendmem --runtime RUNTIME_NAME session status
```

Report the actual status. Recall stays available. Never clear the marker
or read store files directly.
