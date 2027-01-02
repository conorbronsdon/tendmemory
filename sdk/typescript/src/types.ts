/** Field names match the kernel's JSON output. */
export type Authority = "system_of_record" | "principal_statement" | "agent_report" | "untrusted";
export type ReadState = "verified" | "source changed" | "unverifiable" | "never checked";
export type Selector = { kind: string; [field: string]: unknown };

export type Resolution = {
  ref: string;
  class: Authority;
  observed_at: string;
  if_unreadable: "say_unknown" | "ask";
} & (
  | { status: "read"; text: string; reason: null;
      value_type?: "string" | "array" | "object" | "boolean" | "null" | "number" }
  | { status: "unreadable"; text: null; reason: string }
);

export type Entry = {
  id: string;
  section: "main" | "untrusted";
  class: Authority;
  stored_authority: Authority | null;
  kind: string;
  type: "semantic" | "episodic" | "procedural";
  read_state: ReadState;
  last_check: { outcome: "verified" | "source changed"; at: string } | null;
  labels: string[];
  claim: string;
  confirmed?: string;
  /** Sources this read could not match, present only when there are some. */
  unmatched_sources?: { ref: string; where: string; outcome: string; reason: string | null }[];
  reported_sources?: { ref: string; quote: string }[];
} & (
  | { mode: "value"; claim_role: "claim" }
  | {
      mode: "pointer";
      claim_role: "label";
      pointer: {
        ref: string;
        select: Selector;
        instruction: string;
        read_before: "answer" | "act";
        if_unreadable: "say_unknown" | "ask";
      };
      resolved?: Resolution;
    }
);

export interface Lookup {
  requested: string;
  /** May be an eligible successor. Null means content was withheld. */
  entry: Entry | null;
  reasons: string[];
  /** Rendered by the kernel on this same read. Empty when withheld. */
  frame: string;
}

export interface OmittedMatch {
  id: string;
  subject: string;
  read_state: string;
}

export interface RecallResult {
  query: string;
  results: Entry[];
  omitted: number;
  skipped: number;
  omitted_matches: OmittedMatch[];
  withheld?: number;
  token_budget: number;
  reads_left: number;
}

export interface DraftDecision {
  draft: string;
  state: "applied" | "declined";
  at: string;
  receipt: string;
  review_sha256: string;
}

export type DraftStatus =
  | { draft: string; state: "pending"; decline_sha256: string }
  | DraftDecision;

export interface WhatIfResult {
  id: string;
  stale: string[];
  flagged: string[];
  evidence: false;
  notice: string;
}

interface Historical {
  class: "history";
  evidence: false;
  notice: string;
}

export interface Explanation extends Historical {
  id: string;
  status: string;
  eligible_now: boolean;
  ineligible_because: string[];
  banner: string;
  claim?: string;
  read_state?: ReadState;
  lineage?: { parents: string[]; children: string[] };
  [field: string]: unknown;
}

export type HistoryQuery =
  | { id: string; validAt?: never; believedAt?: never }
  | { id?: string; validAt: string; believedAt?: never }
  | { id?: string; validAt?: never; believedAt: string };

export interface HistoryResult extends Historical {
  records: { id: string; banner: string; status: string; claim: string | null }[];
  notes: string[];
}

export type Curator = "lint" | "rot" | "contradiction" | "pattern" | "lineage";

export interface Selection {
  id: string;
  /** Review priority only. A changed assumption is never evidence. */
  dependency_changed?: boolean;
  base_sha256: string;
  record: Record<string, unknown>;
  body: string;
  reads?: {
    ref: string;
    select: Selector;
    outcome: "verified" | "changed" | "failed" | "no_match";
    span?: string;
    sha256?: string;
  }[];
}

export interface Plan {
  curator: Curator;
  prompt: string;
  prompt_sha256: string;
  selection: Selection[];
  renewable: string[];
  not_reached: string[];
  reads: number;
  budget: Record<string, number>;
}

export type Dependency =
  | { record: string; subject?: never; ref?: never }
  | { subject: string; record?: never; ref?: never }
  | { ref: string; record?: never; subject?: never };

export interface Proposal {
  action: "confirm" | "supersede" | "repoint" | "retract" | "merge" | "down_weight" | "amend" | "flag";
  target: string;
  base_sha256: string;
  reasoning?: string;
  confidence?: "low" | "medium" | "high";
  evidence?: { ref: string; select?: Selector; quote?: string }[];
  /** An amend proposal replaces the full list. An empty list removes all assumptions. */
  depends_on?: Dependency[];
  cites?: { id: string; sha256: string }[];
  successor?: { claim: string; [field: string]: unknown };
  valid_to?: string;
  valid_from?: string;
  reason?: string;
  factor?: number;
  kind?: "never_true" | "withdrawn";
  survivor?: string;
  survivor_sha256?: string;
}

/** A `pattern` curator's new record. The kernel assigns `target` and `base_sha256`. */
export interface AddProposal {
  action: "add";
  record: { subject: string; claim: string; type?: "semantic" };
  reasoning: string;
  confidence?: "low" | "medium" | "high";
  /** At least two spans in at least two different files under the source
   * root. The gate refuses a `regex` selector in an add (checked at run time;
   * `Selector.kind` is an open string here). */
  evidence: { ref: string; select: Selector; quote?: string }[];
}

interface Run {
  run: string;
  items: { id: string; action: string; target: string; [field: string]: unknown }[];
  rejected: { index: number; reasons: string[]; [field: string]: unknown }[];
}

export interface ProposalResult extends Run {
  counts: { kept: number; refused: number; stale: number; rechecks_pending: number };
  renewable: string[];
  not_reached: string[];
  rechecks: Record<string, unknown>[];
}

export interface Review extends Run {
  curator: string;
  decided: Record<string, "accepted" | "rejected" | "acknowledged">;
}

export interface CheckResult {
  state: ReadState;
  last_check: Entry["last_check"];
  reason: string | null;
  sources: { ref: string; index: number; outcome: string; reason: string | null }[];
}

export interface DiffReport {
  base: string;
  head: string;
  counts: { candidates: number; affected: number; unreadable: number };
  affected: { id: string; state: ReadState; sources: Record<string, unknown>[] }[];
  unreadable: { id: string; end: string; reason: string }[];
}

/** Inventory of active records, including expired ones. No live source reads. */
export interface MaintenanceStatus {
  as_of: string;
  days: number;
  records: { active: number; sensitive_skipped: number };
  /** Private record IDs appear only when includeDeadlines is true. */
  deadline_details?: {
    items: Array<{
      id: string;
      hot: boolean;
      procedural: boolean;
      boundary: { kind: "valid_to" | "date_reached" | "review"; date: string; days_left: number } | null;
    }>;
    withheld: number;
  };
  deadlines: { reached: number; soon: number; missing: number };
  evidence: { verified: number; changed: number; no_result: number; no_selector: number };
  pending: { drafts: number; reviews: number; config: number };
  unreadable: { records: number; runs: number };
  /** Presentation only. Do not execute output as shell commands. */
  attention: Array<{ count: number; reason: string; command: string }>;
}
