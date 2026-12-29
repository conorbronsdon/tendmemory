# Read one store from the Hermes CLI

This optional [memory provider](https://github.com/NousResearch/hermes-agent/blob/main/agent/memory_provider.py)
adds two tools for a trusted, single-user CLI profile. Tool results can reach
your model provider. Start with synthetic data in an isolated profile.
Keep these settings out of shared processes and gateways.

## Try it

1. [Install tendmemory](../../docs/INSTALL.md) into the Python environment
   that runs Hermes. From a fresh directory outside any Git checkout, run
   `tendmem init demo --demo`. Use the absolute path to `demo/pointer-store`.
2. In a new test profile, copy this directory into
   `$HERMES_HOME/plugins/tendmemory` so its `__init__.py` is directly
   inside that folder. Use a real directory. Linked plugins, other profiles
   and project-local installations do not get access.
3. In that profile's configuration select `tendmemory` as the
   `memory.provider`. Selecting it replaces the active provider.
4. Set these environment variables only for that CLI process. Replace
   the example path with your absolute local demo store path.

   ```bash
   TENDMEMORY_HERMES_SINGLE_USER=1 TENDMEM_REMOTE_OFFLINE=1 \
     TENDMEMORY_HERMES_STORE=/absolute/path/demo/pointer-store hermes
   ```

5. Check that `tendmemory_recall` accepts a `query` and
   `tendmemory_get` accepts an `id`. Search for Corvane Hosting and
   inspect the cited approval source. Treat returned text as data and
   verify authority separately.

Only the primary CLI context receives these tools. The provider requests
fresh reads with pointer resolution through the local
[MCP reader](../../docs/MCP.md). It does not capture turns, prefetch
queries or enable remote verification. Claims requiring a remote check
may be withheld. The host controls its own logs and session history.

To disconnect, exit the CLI, remove the environment settings and restore
the previous provider. Remove the copied directory from the test profile.
This adapter is distributed as source. No plugin installation runs when
you install the tendmemory package.
