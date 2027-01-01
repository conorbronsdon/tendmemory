# Security

**Status: in progress.** The kernel's foundation (slice A: the record model,
the file store, capture, `get`, `lint`, `doctor` and configuration) exists and
can be attacked, as do the sensitive sidecar, `erase` and break-glass `scrub`.
The CLI, adapters, local explorer and MCP server are available.
Curator and approval workflows still include design commitments. This file states the security stance the design commits
to, so it can be argued with now. What the code covers is in
[docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md).

## Reporting

For a design weakness that puts nobody at risk by being public, open an
ordinary issue. That is the usual case while this is a design.

For anything that should not be public, use GitHub's private vulnerability
reporting on this repository (Security tab, "Report a vulnerability"). If
that option is not shown, open an issue that says you have a private report
and includes no detail, and a maintainer will arrange a channel.

## What the tool is trusted to do

- Keep stored content from acting as instructions. A record is data. No
  record is an approval or grants a permission.
- Keep content from untrusted sources from becoming a rule, entering the
  always-loaded set, or changing which trusted records are selected.
- Keep the curator from changing memory. It proposes, and a separate reviewed
  step applies.
- Refuse memory content as evidence for changing memory.
- Make every lowering of a protection visible, and require a person for it.

These are structural constraints. They are not guarantees: a model that reads
quoted text can still be persuaded by it. The design says "structurally
constrained" and avoids "enforced" for that reason.

## What it is not

- **Not a sandbox.** A process with the user's file access can read history,
  edit records by hand, and forge receipts. Controls against that are
  tripwires, and the docs label them as tripwires.
- **Not proof of who attested or configured.** On a file store an agent
  with file access can forge an attest or config receipt, including the
  commit that adds it. The kernel ignores receipts that no kernel commit
  added and `doctor` names them, but that is a tripwire, not a control.
  The same holds for apply receipts: apply reads only those the audit
  counts, and a hand commit whose subject looks like the kernel's
  (`tendmem apply: ...`) and whose files fit the receipt's scope still
  counts. Decision records are unsigned files too: an apply receipt
  edited by hand after an apply returned items stale or refused no longer
  counts, so the same decision can apply again once the evidence matches
  what was reviewed, and a hand-written, shape-valid decision record that
  marks a flag acknowledged drops its recall label on read, with no review
  call. A decision that confirms a correction's wording can raise it to
  `system_of_record`, so apply also checks that one `tendmem review` commit
  added that decision and nothing changed it since. A forged commit with
  that subject still passes, as does a forged apply commit that carries the
  confirmation's receipt; `doctor` does not repeat the check later. Signed decisions or the database backend (0.5)
  are the fix.
- **Not a guard on registered files.** A file in the source registry is
  only as trustworthy as who can write it; don't register files an agent
  edits. Its content is read as the system of record by design. Paths
  that pass through a link or junction are not verified, and an approval
  holds only for the source root it was made against.
- **Not a secret store.** Credential shapes are rejected at capture.
- **Not a credential holder for remote reads.** The GitHub reader
  (`remote-readers`) takes a token only from the environment
  (`TENDMEM_GITHUB_TOKEN`, `GITHUB_TOKEN` or `GH_TOKEN`) at each request.
  Nothing writes it to the store, its config, receipts, `.derived/` or any
  output, and failure reasons are a fixed vocabulary that carries no
  response text. Requests are GET only, to api.github.com, over a direct
  connection (no proxy from the environment or the platform) with a TLS
  context that keeps no key log, follow no redirect, and carry the token
  only for a locator an approved registry entry names for the record's
  subject; use a token with read access only. The context-drift checker
  runs with an environment of named variables only (paths, home, temp
  and locale), so no credential reaches it. Everything fetched is
  untrusted data unless the registry declares the field structured. The
  network is reached only through the reader the `tendmem` command wires;
  no setting points it at another host or at recorded files.
- **Not access control on plain files.** Anyone who can read a store's
  repository can read every record in it. Per-record access needs the
  database backend.
- **Not a check on who a restore reaches.** Scope names are not
  identities until `access-inheritance` exists, so restore cannot verify
  reader sets. Every record keeps its own scope, a record is never restored
  with a wider scope than it was exported with, and the person confirming a
  restore is shown the exporting and destination scopes and every record
  whose scope differs. Whoever can read the destination's files can read
  every restored record.
- **Not a gate against code already running.** `restore`, `config
  confirm` and the other person checks guard the command line, library and
  server surface. Code running in the same process, or any process with
  the user's file access, can write record files directly.
- **Not proof against forged restore bookkeeping.** `restore-recover`
  trusts the store's own .git bookkeeping (the unfinished-restore marker,
  the staging directory and the restore commit, tied together by a random
  nonce). A process able to forge those can delete the files itself, so
  forging them is out of scope, as forging a receipt is.
- **Not authentication of a person.** The person gate checks for an
  interactive terminal and a typed phrase, so an agent that controls a TTY
  can satisfy it. It is a speed bump, not authentication. Browser approval
  (`tendmem ui --approve`) is the same strength: it starts only from an
  interactive terminal with a typed phrase, and an agent that controls the
  terminal or drives the user's browser can still approve through it. So
  can a service worker that another local web page left in that browser on
  the same port. Approval takes a free port and refuses `--port`, so that
  port cannot be known ahead, but a page that ran on many ports could still
  have left one there. A new private window has no earlier workers.
- **Not attestable erasure on plain files.** Erasing a sensitive record
  destroys its key on this machine. The tool cannot prove that no backup
  holds a copy. Each erase receipt lists what it could not reach. A key
  directory, the fallback where there is no OS keyring, must be kept out of
  backups and sync folders: a copy of it and of `.sidecar/` together can
  open every entry they both hold.
- **Not a push.** `scrub` rewrites the store's own history and never
  pushes or force-pushes. A remote keeps the scrubbed content until
  everything on it that holds the old history is replaced or deleted, and
  other clones and forks keep it regardless. Change any password or key that
  leaked, whatever you push. The
  scrub receipt lists the remotes tendmem has seen in the store's git config,
  by name, and how to see where git would push. It gives no address and no
  ready-made push command, because git's settings can redirect a push. It does
  not cover a remote's other addresses when it has several, push URLs, files in `.git/remotes` or `.git/branches`, or a push
  straight to a URL.
- **Not safe to open a store you did not create.** A store's .git directory
  is trusted as executable configuration. The kernel's git commands set the
  hooks path to a location under .git/HEAD, which is a file, so no hook
  file runs, whether it sits in .git/hooks or in a hooks path the store's
  own config names. The kernel refuses to write while the store's git
  config (.git/config or .git/config.worktree), or a file either includes,
  declares hooks (`hook.<name>.*`), and `doctor` reports them. The kernel
  turns off git's signature display, so no signature program the config
  names runs when a store is read. If the config asks for signed commits
  (`commit.gpgSign`), the signing program it names does run when a change is
  committed. Filters configured in the store's own
  git config or .gitattributes still run when records are added, and when
  `doctor` or another command asks git what has changed, so never open a
  store directory you did not create.
- **Not proof that each item in a batch was read.** `tendmem review --batch`
  prints every proposal and takes one typed phrase for up to 20 of them. A
  person can confirm without reading them all, and one reason is saved with
  each. It accepts retractions only, which hide a memory and add nothing,
  and refuses a proposal that is no longer the one shown.
- **Not proof that a click in the chat is yours.** With `chat_approval` on
  (it is off by default), a click on a question in Claude Code records review
  decisions. This is weaker than the terminal. Tend writes the question and
  takes the answer from Claude Code's hooks, and it cannot verify who
  answered. A process that can run commands can pipe the same input to the
  hook command, and another hook or a program that hosts Claude Code can fill
  in an answer. The click that turns the setting on has the same limits, so
  the setting does not hold back an agent that sets out to forge one. An
  agent that only asks the question cannot answer it for you: Claude Code
  puts it to the person, and Tend refuses one that arrives with an answer.
  It covers retractions and rejections only.
- **Not protected against concurrent local tampering.** Another local
  process changing the store's parent directories while the kernel works
  (for example swapping one for a link during `init`) is out of scope. So
  is another process changing paths, the git index or the working tree
  during `erase` or `scrub`: between the kernel's checks and its writes
  (a link swapped in after the path check, a file changed after the index
  check and before `git commit`), or while the person is being asked
  (unrelated changes staged then). Erase and scrub check the store before
  the prompt and again after it, and refuse what those checks see; they do
  not hold the store still between a check and a write.
- **Not a poisoning detector.** There is no classifier that tries to spot
  malicious text. The defences are how records are typed, stamped, and
  rendered.

## Network and execution

- The kernel makes no model calls and needs no API key.
- It reads the network only through readers a person registered, with
  read-only credentials the user supplies. Nothing fetched is ever executed.
- The stdio [MCP server](docs/MCP.md) defaults to read tools. The optional
  request mode writes inbox drafts and proposals to Git and allows protection
  requests. A person must confirm reductions. No client can apply a record
  through MCP. Connect a
  client you trust with memory and source text. Results can reach its model
  provider. Reads can update derived caches and use configured remote readers.
- The [local explorer](docs/EXPLORER.md) binds to loopback and never makes
  remote reads. Any local process can read the served data. Use it on a
  trusted machine, avoid forwarding the port, and close the tab and any
  duplicate of it after use.
  Neither interface opens sensitive sidecar entries.
- Selectors use bounded patterns matched in linear time. Locators with path
  traversal are rejected.

## Where the detail is

The threat model, with what each control leaves uncovered, is
[DESIGN.md section 13](docs/DESIGN.md#13-threat-model). The attack fixtures
that test it are in [EVAL.md](docs/EVAL.md).
