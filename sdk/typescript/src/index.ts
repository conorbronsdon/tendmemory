import { execFile } from "node:child_process";
import { resolve } from "node:path";
import type {
  AddProposal, CheckResult, DiffReport, Curator, DraftDecision, DraftStatus, Explanation, HistoryQuery,
  HistoryResult, Lookup, Plan, MaintenanceStatus,
  Proposal, ProposalResult, RecallResult, Review, WhatIfResult,
} from "./types.js";

export type * from "./types.js";

export interface MemoryOptions {
  /** Path to the installed Python CLI executable. Defaults to tendmem on PATH. */
  executable?: string;
  /** Allow the CLI to use its configured remote readers. Defaults to offline. */
  remote?: boolean;
  /** Receive CLI warnings on successful operations. */
  onWarning?: (message: string) => void;
}

export interface RecallOptions {
  /** Exact subject or a parent path. Pass an empty query to browse it. */
  subject?: string;
  /** Only memories that cite this file, given from the source root or as an absolute path. */
  path?: string;
  /** Require any (default) or all query words in each result. */
  match?: "any" | "all";
  resolve?: boolean;
  fresh?: boolean;
  tokenBudget?: number;
  readBudget?: number;
}

export type TurnOptions = {
  format?: "kernel" | "codex" | "claude-code";
  role?: "user" | "assistant" | "tool";
  limit?: number;
} & (
  | { list: true; query?: never; first?: never; last?: never }
  | { query: string; list?: never; first?: never; last?: never }
  | { first: number; last?: number; list?: never; query?: never }
);

export interface TurnResult {
  notice: string;
  session: string;
  more: boolean;
  results: Array<{ ref: string; record: string; role: "user" | "assistant" | "tool"; turn: number; text?: string }>;
}

export class MemoryError extends Error {
  constructor(message: string, readonly code: number | string | null) {
    super(message);
    this.name = "MemoryError";
  }
}

function searchArgs(query: string | null, options: RecallOptions, json: boolean): string[] {
  const args = ["recall"];
  if (json) args.push("--json");
  if (options.subject !== undefined) args.push("--subject=" + options.subject);
  if (options.path !== undefined) args.push("--path=" + options.path);
  if (options.match !== undefined) args.push("--match=" + options.match);
  if (options.resolve) args.push("--resolve");
  if (options.fresh) args.push("--fresh");
  for (const [flag, value] of [["--budget", options.tokenBudget], ["--read-budget", options.readBudget]] as const) {
    if (value === undefined) continue;
    if (!Number.isSafeInteger(value) || value < 0) throw new RangeError(flag + " needs a non-negative integer");
    args.push(flag, String(value));
  }
  return query === null ? [...args, "--batch"] : [...args, "--", query];
}

/** Trusted local client. Uses the CLI's permissions, including unlocked sidecars. */
export class Memory {
  readonly root: string;
  readonly #options: MemoryOptions;

  constructor(store: string, options: MemoryOptions = {}) {
    if (!store) throw new TypeError("Specify a store path");
    this.root = resolve(store);
    this.#options = { ...options };
  }

  // Never pass shell strings or expose Node's raw error, which includes the
  // command line and can contain the query or local paths.
  #run(args: string[], statuses: number[] = [], input?: string): Promise<string> {
    return new Promise((ok, fail) => {
      const env = { ...process.env };
      if (!this.#options.remote) env.TENDMEM_REMOTE_OFFLINE = "1";
      const child = execFile(
        this.#options.executable ?? "tendmem",
        ["--store", this.root, "--runtime", "typescript", ...args],
        { env, encoding: "utf8", maxBuffer: 16 * 1024 * 1024, windowsHide: true },
        (error, stdout, stderr) => {
          const code = error?.code ?? null;
          if (error && !(typeof code === "number" && statuses.includes(code) && stdout.trim())) {
            const message = code === "ENOENT" ? "Install tendmem or specify its executable path"
              : stderr.trim().startsWith("refused:") ? stderr.trim()
              : "tendmem " + args[0] + " failed";
            fail(new MemoryError(message, code));
            return;
          }
          try {
            if (stderr.trim()) this.#options.onWarning?.(stderr.trim());
            ok(stdout);
          } catch (err) {
            fail(err);
          }
        },
      );
      // A CLI that refuses the store may close stdin before receiving the
      // proposals. Its exit status and diagnostics provide the useful error.
      child.stdin?.on("error", (err: NodeJS.ErrnoException) => {
        if (err.code !== "EPIPE") fail(new MemoryError("Could not send request", err.code ?? null));
      });
      child.stdin?.end(input);
    });
  }

  async #json<T>(args: string[], statuses?: number[], input?: string): Promise<T> {
    const output = await this.#run(args, statuses, input);
    try {
      return JSON.parse(output);
    } catch {
      throw new MemoryError("Unexpected tendmem output. Check that CLI and SDK versions match.", "INVALID_JSON");
    }
  }

  get(id: string, options: { resolve?: boolean; fresh?: boolean } = {}): Promise<Lookup> {
    const flags = options.resolve ? ["--resolve"] : [];
    if (options.fresh) flags.push("--fresh");
    return this.#json(["get", "--frame", "--json", ...flags, "--", id], [3]);
  }

  /** True only for this exact record, even if get would follow a successor. */
  async eligible(id: string): Promise<boolean> {
    const { entry } = await this.get(id);
    return entry?.id === id;
  }

  /** Search up to 32 queries in order. Both budgets cover the entire list. */
  async recallMany(queries: readonly string[], options: RecallOptions = {}): Promise<RecallResult[]> {
    if (!Array.isArray(queries) || queries.length < 1 || queries.length > 32 ||
        queries.some(q => typeof q !== "string" || Array.from(q).length > 4096)) {
      throw new RangeError("expected 1 to 32 queries, each at most 4096 characters");
    }
    return this.#json(searchArgs(null, options, true), [], JSON.stringify(queries));
  }

  async recall(query: string, options: RecallOptions = {}): Promise<RecallResult> {
    return this.#json(searchArgs(query, options, true));
  }

  /** A fresh read with the kernel's original framing and escaping. */
  async frames(query: string, options: RecallOptions = {}): Promise<string> {
    return (await this.#run(searchArgs(query, options, false))).replaceAll("\r\n", "\n");
  }

  /** Read exact eligible quotes from one explicit transcript. Treat all results as untrusted history. */
  turns(session: string, file: string, options: TurnOptions): Promise<TurnResult> {
    const args = ["turns", "--json", "--session=" + session, "--transcript=" + file];
    if (options.format !== undefined) args.push("--transcript-format=" + options.format);
    if (options.role !== undefined) args.push("--role=" + options.role);
    if (options.limit !== undefined) args.push("--limit=" + options.limit);
    if ("list" in options && options.list) args.push("--list");
    if ("query" in options && options.query !== undefined) args.push("--query=" + options.query);
    if ("first" in options && options.first !== undefined) args.push("--first=" + options.first);
    if ("last" in options && options.last !== undefined) args.push("--last=" + options.last);
    return this.#json(args);
  }

  hot(): Promise<{ hot_set: string; regenerated: boolean }> {
    return this.#json(["recall", "--hot", "--json"]);
  }

  why(id: string): Promise<Explanation> {
    return this.#json(["why", "--json", "--", id]);
  }

  /** Forecast a retraction. Requires the dependencies module. */
  whatif(id: string): Promise<WhatIfResult> {
    return this.#json(["whatif", "--json", "--", id]);
  }

  history(query: HistoryQuery): Promise<HistoryResult> {
    const args = ["history", "--json"];
    if (query.validAt !== undefined) args.push("--valid-at=" + query.validAt);
    if (query.believedAt !== undefined) args.push("--believed-at=" + query.believedAt);
    if (query.id !== undefined) args.push("--", query.id);
    return this.#json(args);
  }

  /** Local metadata only. Last comparisons can be stale. */
  async status(days = 7, options: { includeDeadlines?: boolean } = {}): Promise<MaintenanceStatus> {
    if (!Number.isSafeInteger(days) || days < 0 || days > 365) {
      throw new RangeError("days must be a whole number from 0 to 365");
    }
    const args = ["status", "--json", "--days", String(days)];
    if (options.includeDeadlines === true) args.push("--deadlines");
    return this.#json(args);
  }

  /** Opaque handles only. Draft text stays in the terminal review. */
  pendingDrafts(): Promise<string[]> {
    return this.#json(["inbox", "list", "--json"]);
  }

  draftStatus(draft: string): Promise<DraftStatus> {
    return this.#json(["inbox", "status", "--json", "--", draft]);
  }

  draftHistory(): Promise<DraftDecision[]> {
    return this.#json(["inbox", "history", "--json"]);
  }

  /** Compare sources without renewing review dates. */
  check(): Promise<Record<string, CheckResult>> {
    const flags = this.#options.remote ? ["--remote"] : [];
    return this.#json(["check", "--json", ...flags]);
  }

  impact(base: string): Promise<DiffReport> {
    return this.#json(["impact", "--format", "json", "--base=" + base], [1]);
  }

  plan(curator: Curator): Promise<Plan> {
    return this.#json(["curate", "--plan", "--", curator]);
  }

  /** Submit to the kernel gate. Partial and full rejections are normal results. */
  async propose(curator: Exclude<Curator, "lint">, proposals: readonly (Proposal | AddProposal)[], model?: string): Promise<ProposalResult> {
    if (!Array.isArray(proposals)) throw new TypeError("Expected a list of proposals");
    const flags = model === undefined ? [] : ["--model=" + model];
    return this.#json(["curate", "--json", "--proposals", "-", ...flags, "--", curator],
      [1, 3], JSON.stringify(proposals));
  }

  /** Inspect an existing run without recording a decision. */
  review(run: string): Promise<Review> {
    return this.#json(["review", "--format", "json", "--", run]);
  }
}
