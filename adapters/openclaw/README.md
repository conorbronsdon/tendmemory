# Read one store from OpenClaw

Use this with a trusted, single-user Gateway and a disposable demo first.
Anyone who can invoke these tools may read store content, including history.
The client may send results to its model provider. This is a manual MCP
connection. Recall happens when the agent calls a tool.

1. [Install tendmemory](../../docs/INSTALL.md) on the Gateway host. In a
   fresh directory outside a Git checkout, run `tendmem init demo --demo`.
   Use the absolute path to `demo/pointer-store` for a fresh example.
2. Locate the executable with `command -v tendmem` or
   `(Get-Command tendmem).Source` in PowerShell. From the checkout, run
   this example with your paths:

   ```bash
   python adapters/openclaw/snippet.py --executable '/opt/tools/bin/tendmem' --store '/home/demo user/demo/pointer-store'
   ```

   Use drive paths on Windows and Linux paths inside WSL. The helper
   checks path syntax only. It never runs the executable, reads the store
   or modifies configuration. Inspect the printed JSON.
3. In an isolated profile, add only the generated `tendmemory` entry to
   [OpenClaw's MCP settings](https://docs.openclaw.ai/tools/mcp).
   Keep the argument array, environment and tool filter intact. Avoid
   overwriting existing servers.
4. Run `openclaw mcp doctor tendmemory --probe`. The
   [read-only server](../../docs/MCP.md) exposes `recall`, `get`, `why`
   and `history`. Use `fresh: true` with recall and get before relying on
   a value. The generated configuration disables remote verification,
   so claims needing that verification may be withheld.
5. Remove the server entry to disconnect. Check access again after
   restarting the profile.
