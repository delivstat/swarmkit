export interface HealthResponse {
	status: string;
	workspace: string;
	/** The runtime hosting this portal. Empty when serve runs uninstalled from a source tree. */
	runtime_version?: string;
	/** The portal's own version — a SEPARATE package from the runtime, so one number cannot
	 * answer "what version am I running". Empty when serve runs headless. */
	webui_version?: string;
}

/** One row of GET /storage — where a single store's data actually lives. */
export interface StorageTarget {
	store: string;
	backend: string;
	/** Redacted for postgres (the URL carries a password); "workspace-local" for sqlite. */
	location: string;
	/** Which setting won: env, storage.<kind>, storage.runtime, or default. */
	source: string;
}

export interface StorageReport {
	stores: StorageTarget[];
	/** Configured remote, but a populated local SQLite still exists — rows the UI cannot see. */
	warnings: string[];
	/** Stores whose configuration cannot be honoured (a postgres backend with no URL) — one
	 * sentence per cause, the stores it covers named first. Absent on older runtimes. */
	problems?: string[];
}

/** One known environment variable, from GET /system. Curated — never a raw os.environ dump, so a
 * credential cannot reach this page by accident. Secret values report only set/unset. */
export interface EnvVarStatus {
	name: string;
	group: string;
	description: string;
	set: boolean;
	/** Masked for URLs, the literal "set" for secrets, null when unset. */
	value: string | null;
	sensitive: boolean;
}

/** One resolved entry from the workspace's own workspace.env.yaml. Read from the file on every
 * request, so a parameter a new feature introduces appears here with no code change. */
export interface WorkspaceProperty {
	name: string;
	/** Resolved (${ENV_VAR} already substituted). "set" when the NAME suggests a credential. */
	value: string;
	sensitive: boolean;
}

export interface SystemReport {
	workspace: string;
	runtime_version?: string;
	webui_version?: string;
	storage: StorageReport;
	environment: EnvVarStatus[];
	properties: WorkspaceProperty[];
}

/**
 * Every status a job row can actually hold.
 *
 * The union used to stop at `failed`, so a run that PARKED — `deferred` since 1.182.0, `stopped`
 * since 1.193.0 — had a status TypeScript said was impossible, and `interrupted` (written by the
 * stale-job sweep and by Ctrl-C) had been outside it for longer still. A type that excludes states
 * the server sends is worse than `string`: it makes a wrong narrowing look checked.
 *
 * - `deferred` — parked on a human gate; resumable.
 * - `stopped` — a human asked it to stop; resumable (design/details/stopping-a-run.md).
 * - `interrupted` — the process went away mid-run; state may be on the checkpoint.
 */
export type JobStatus =
	| "pending"
	| "running"
	| "completed"
	| "failed"
	| "deferred"
	| "stopped"
	| "interrupted";

export interface JobResponse {
	/* The run itself, not only what it returned. These were all in the store and dropped by the
	 * API, so a run's page could say what came back and nothing about the run. */
	input: string;
	version: string | null;
	created_at: string;
	completed_at: string | null;
	source: string | null;
	correlation_id: string | null;
	usage_input_tokens: number | null;
	usage_output_tokens: number | null;
	usage_cost_usd: number | null;
	job_id: string;
	status: JobStatus;
	topology: string;
	output: string | null;
	error: string | null;
}

export interface JobListItem {
	job_id: string;
	topology: string;
	version: string | null;
	status: JobStatus;
	created_at: string;
	completed_at: string | null;
}

/** A job as recorded in the durable store — survives a restart, and carries usage.
 *
 * `/jobs` is the in-memory JobStore: only this process, gone on restart. `/jobs/history` is this.
 * Both contain a job from the moment it is created, so the two lists overlap while it runs. */
export interface PersistedJob {
	job_id: string;
	topology: string;
	version: string | null;
	status: JobStatus;
	created_at: string;
	completed_at: string | null;
	usage_input_tokens: number | null;
	usage_output_tokens: number | null;
	usage_cost_usd: number | null;
	/** The group this run was started in — a ticket, a conversation, an A2A context. Null for a
	 * standalone run. */
	correlation_id: string | null;
	/** Which front door produced it — "serve" | "cli" | "pipeline" | "chat" | "a2a". Null for rows written
	 * before the column existed; those are shown as unattributed rather than guessed at. */
	source: string | null;
}

export interface SkillItem {
	id: string;
	category: string;
}

/** GET /api/skill-catalogue — the swarmkit-skills catalogue as `swarmkit skill list --available`
 * sees it, plus whether each skill is already in this workspace. */
export interface SkillCatalogue {
	source: string;
	bundles: {
		id: string;
		name: string;
		description: string;
		skills: string[];
		verification: { state?: string; checked_at?: string; detail?: string };
		requires_runtime: string | null;
	}[];
	skills: {
		id: string;
		bundle: string;
		name: string;
		description: string;
		backing: string;
		server: string | null;
		installed: boolean;
	}[];
}

/** POST /api/skills/add — the plan (`skill add --dry-run`) and, unless dry_run, what was applied. */
export interface SkillAddResult {
	skill_files: Record<string, string>;
	server_entry: Record<string, unknown> | null;
	/** The same entry as the YAML `swarmkit skill add` prints and writes. */
	server_fragment: string;
	server_state: "new" | "same" | "differs";
	notes: string[];
	applied: { skill_files: string[]; server: boolean } | null;
}

/** GET /api/skills/check — one row per mcp_tool skill. */
export interface MissingCredential {
	credential_id: string;
	/** Authorization server (RFC 8414). Omitted when the runtime can't infer it from the
	 * endpoint — the UI should still name the credential_id. */
	issuer?: string;
	/** Setup topology that will register this credential (SwarmKit #1012 SETUP_TOPOLOGIES map).
	 * Omitted when the provider's issuer isn't in the map. */
	setup_topology?: string;
}

export type ActivateSkillResult =
	| { ok: true; requiresCredentials: string[] }
	| { ok: false; missing: MissingCredential[] };

export interface SkillCheckRow {
	skill_id: string;
	server_id: string;
	tool: string;
	status: "ok" | "missing" | "server-failed";
	detail: string;
}

export interface ValidateResponse {
	valid: boolean;
	workspace_id: string;
	topologies: string[];
	skills: string[];
	archetypes: string[];
}

export interface CanaryVersionMetrics {
	total_runs: number;
	failed_runs: number;
	error_rate: number;
	avg_drift: number;
	window_start: string;
}

export interface CanaryPromoteCriteria {
	min_runs: number;
	error_rate_below: number;
	drift_below: number;
	window_minutes: number;
}

export interface CanaryVersionStatus {
	version: string;
	weight: number;
	metrics?: CanaryVersionMetrics;
	promote_when?: CanaryPromoteCriteria;
}

export interface CanaryRouteStatus {
	topology: string;
	versions: CanaryVersionStatus[];
}

export interface CanaryPromotion {
	topology: string;
	promoted_version: string;
	old_weights: string;
	metrics: string;
	timestamp: string;
}

export interface CanaryStatus {
	enabled: boolean;
	routes: CanaryRouteStatus[];
	promotions: CanaryPromotion[];
}

export interface TriggerConfig {
	id: string;
	type: string;
	enabled: boolean;
	targets: string[];
	config: Record<string, unknown>;
}

export interface ConversationListItem {
	id: string;
	topology: string;
	turns: string;
	updated: string;
	last_message: string;
}

export interface TurnUsage {
	input_tokens: number;
	output_tokens: number;
	total_tokens: number;
	by_model: Record<string, { input: number; output: number }>;
}

export interface TraceToolCall {
	tool_name: string;
	arguments: Record<string, unknown>;
	result_length: number;
	duration_ms: number;
	error: string | null;
}

export interface TraceAgentStep {
	agent_id: string;
	model: string;
	duration_ms: number;
	input_tokens: number;
	output_tokens: number;
	tool_calls: TraceToolCall[];
}

export interface TraceData {
	run_id: string;
	duration_ms: number;
	llm_calls: number;
	agent_steps: TraceAgentStep[];
}

export interface ConversationTurn {
	role: "human" | "swarm";
	content: string;
	timestamp: string;
	usage?: TurnUsage;
	events?: { event_type: string; agent_id: string }[];
	trace?: TraceData;
}

export interface ConversationDetail {
	id: string;
	topology: string;
	turns: ConversationTurn[];
	created_at: string;
	updated_at: string;
}

export interface SendMessageResponse {
	output: string;
	turns: number;
	conversation_id: string;
}

/** A node in a run's span tree (GET /observability/runs/{id}/trace) — for the waterfall. */
export interface TraceSpan {
	name: string;
	start_ns: number;
	end_ns: number;
	duration_ms: number;
	attributes: Record<string, unknown>;
	error: string | null;
	children: TraceSpan[];
}

/** An append-only audit event (GET /audit) — read-only. */
export interface AuditEvent {
	event_id: string;
	event_type: string;
	agent_id: string;
	agent_role: string | null;
	timestamp: string | null;
	topology_id: string | null;
	skill_id: string | null;
	run_id: string | null;
	payload: Record<string, unknown>;

	/* The M6 detail. The store has held all of it since M6; `/audit` began returning it in
	 * runtime 1.153.0, which is what makes the log say what an event was FOR. */
	policy_decision: "allow" | "deny" | null;
	policy_reason: string | null;
	skill_category:
		| "capability"
		| "decision"
		| "coordination"
		| "persistence"
		| null;
	inputs: Record<string, unknown> | null;
	outputs: Record<string, unknown> | null;
	verdict: "pass" | "fail" | "needs-review" | null;
	reasoning: string | null;
	confidence: number | null;
	model_provider: string | null;
	model_name: string | null;
	tokens_in: number | null;
	tokens_out: number | null;
	cost_usd: number | null;
	duration_ms: number | null;
	error: Record<string, string> | null;
	parent_event_id: string | null;
}

/** Per-run usage totals — the flat shape GET /usage/{job_id} returns (no by-model breakdown). */
export interface JobUsage {
	/** The number of run_usage rows — one per model billed, not the number of model calls. */
	total_calls: number;
	total_input_tokens: number;
	total_output_tokens: number;
	total_cache_tokens: number;
	total_cost_usd: number;
}

export interface UsageSummary {
	summary: {
		total_calls: number;
		total_input_tokens: number;
		total_output_tokens: number;
		total_cache_tokens: number;
		total_cost_usd: number;
	};
	by_model: {
		model: string;
		calls: number;
		input_tokens: number;
		output_tokens: number;
		cost_usd: number;
	}[];
}

export interface ResolvedAgent {
	id: string;
	role: string;
	source_archetype: string | null;
	model: Record<string, unknown> | null;
	skills: string[];
	/** Ordering rules over this agent's skills (design/details/skill-prerequisites.md):
	 * `{guarded: [prerequisite, ...]}`. The guarded skill is refused until every prerequisite has
	 * returned successfully in the same run, so this is part of what the agent may do — not
	 * decoration. Absent or empty ⇒ no ordering rules. */
	requires?: Record<string, string[]>;
	/** Optional per-artifact quality gate (design/details/gate-funnel.md): a Funnel id (the topology
	 * schema annotates `funnel` as an `x-swarmkit-ref: funnel`) — or, for a staged canvas edit, the
	 * raw funnel value. Drives the "gated" badge on the agent card. Absent ⇒ no gate. */
	funnel?: string | Record<string, unknown> | null;
	children?: ResolvedAgent[];
}

/** What `POST /jobs/{id}/stop` answers (design/details/stopping-a-run.md). */
export interface StopJobResponse {
	job_id: string;
	/** ISO timestamp of the request. */
	stop_requested_at: string;
	/** True when a stop was already pending — asking twice is not an error. */
	already_requested?: boolean;
	/** Human-readable: when it takes effect, and what it does not do. */
	detail: string;
}

export interface TopologyDetail {
	id: string;
	version: string;
	description: string | null;
	resolved: ResolvedAgent;
}

export interface ArchetypeDetail {
	id: string;
	name: string;
	description: string;
	role: string;
	defaults: {
		model: Record<string, unknown> | null;
		skills: string[];
	};
}

export interface SkillDetail {
	id: string;
	name: string;
	description: string;
	category: string;
	implementation_type: string | null;
}

/** One stage's outgoing edge in a pipeline's gate coverage (GET /api/pipelines/{id}/gate-coverage).
 * Mirrors the Python payload (snake_case). See design/details/gate-coverage-and-comprehension-debt.md. */
export interface GateCoverageStage {
	stage: string;
	/** "passthrough" (no gate) | "human" (a funnel — always ends in a human approve). */
	gate: "passthrough" | "human";
	funnel: string | null;
	/** subset of ["validate","judge","review"] present on the funnel, weak→strong. */
	pre_filters: string[];
	/** entered by an event no stage emits (CI / a rig / SAST). */
	external_entry: boolean;
	/** nothing downstream consumes this stage's success — no onward edge to gate. */
	terminal: boolean;
	/** the stage's plan-first objective, or null if it declares none (a coverage gap). */
	objective: string | null;
}

/** A pipeline's gate coverage — every stage classified, the narrowest verified edge named. */
export interface GateCoverage {
	pipeline: string;
	verdict: string;
	narrowest: string | null;
	stages: GateCoverageStage[];
}

/** One suspiciously-fast approval in the comprehension telemetry (GET /comprehension). */
export interface ComprehensionFastApprove {
	gate_id: string;
	run_id: string | null;
	latency_seconds: number;
	distinct_approvers: number;
	timestamp: string;
}

/** Comprehension-debt signals from the audit log (read-only, never a gate). Mirrors the Python
 * payload. `threshold_seconds` is the active fast-approve threshold — the UI shows it pre-set. */
export interface Comprehension {
	verdict: string;
	threshold_seconds: number;
	approvals_seen: number;
	fast_approvals: ComprehensionFastApprove[];
	deferred: string[];
}

/** A governed-memory current-state row (GET /memory, /memory/item). Mirrors memory_to_dict. */
/** GET /memory/config — the effective `memory` block (design/details/memory-by-default.md). */
export interface MemoryConfig {
	enabled: boolean;
	reader: {
		max_results: number;
		similarity_threshold: number;
		search_scope: string;
	};
	writer: { min_output_length: number };
	/** Bindings the workspace wrote itself under governance.decision_skills. */
	explicit: string[];
	/** Whether a governed store is wired (the governed-memory skill is present). */
	governed_store: boolean;
}

export interface MemoryItem {
	key: string;
	subject: string;
	attribute: string;
	value: string;
	type: string;
	confidence: number;
	valid_from: string;
	last_reinforced_at: string;
	reinforce_count: number;
	source: string | null;
	status: string;
}

/** One append-only change on a memory's timeline (GET /memory/item?history=true). */
export interface MemoryChange {
	id: number;
	op: string; // new | reinforce | update | refine | contradict
	before: Record<string, unknown> | null;
	after: Record<string, unknown>;
	reason: string;
	decided_by: string; // deterministic | skill | curator
	timestamp: string;
}

/** A parked contradiction awaiting a curator decision (GET /memory/quarantine). */
export interface MemoryQuarantineItem {
	id: number;
	memory_key: string;
	candidate: Record<string, unknown>;
	current_value: string;
	reasoning: string;
	status: string; // pending | accepted | rejected
	created_at: string;
	resolved_at: string | null;
	resolved_by: string | null;
}

/** A pipeline run's lifecycle status (GET /pipelines/sagas). Domain-neutral saga state. */
export type SagaStatus =
	| "active"
	| "parked"
	| "completed"
	| "rejected"
	| "failed";

/** One pipeline run, list-shape (GET /pipelines/sagas). Searchable by correlation id. */
export interface SagaSummary {
	correlation_id: string;
	graph: string;
	status: SagaStatus;
	current_stage: string | null;
	passed_stages: string[];
	pending_gate_stage: string | null;
	tag: string;
	created_at: string;
	updated_at: string;
}

/** One append-only timeline entry of a run (started / completed / parked / resumed / rejected …). */
export interface SagaTimelineEntry {
	seq: number;
	at: string;
	stage: string | null;
	kind: string;
	detail: string;
}

/** A single pipeline run in full (GET /pipelines/sagas/{id}) — summary + artifacts + timeline. */
export interface SagaDetail extends SagaSummary {
	/** stage id → artifact reference (content is fetched lazily per node). */
	artifacts: Record<string, string>;
	/** stage id → number of attempts (a retry bumps the count). */
	attempts: Record<string, number>;
	timeline: SagaTimelineEntry[];
}

/** A node's input + produced artifact, lazy-loaded on selection
 * (GET /pipelines/sagas/{id}/node/{stage}). */
export interface SagaNodeArtifact {
	stage: string;
	ref: string | null;
	content: string | null;
	/** Reference + content of the input this node received (null if none was recorded). */
	input_ref: string | null;
	input: string | null;
}

/** A pending harness gate (GET /review) — a §6.2 permission or §6.3 input request awaiting a human. */
export interface ReviewGate {
	id: string;
	kind: "permission" | "input" | "role_task" | "tool_call" | "other";
	agent_id: string;
	topology_id: string;
	skill_id: string;
	reason: string;
	status: "pending" | "approved" | "rejected" | "changes-requested";
	answer: string;
	capability: string;
	/** A `strict` tool call (kind `tool_call`): which provider (`mcp`, `command`, `agent`), the
	 * server/pack/target and tool, and the arguments as stored (JSON, possibly cut short). */
	provider: string;
	server: string;
	tool: string;
	arguments: string;
	/** What the call will run beyond its arguments: for a desktop created from an agent-written
	 * stack, the whole stack with its hash (desktop-stacks.md §3). Empty otherwise; absent from
	 * runtimes before 1.280.0. */
	details?: string;
	question: string;
	options: string[];
	free_text_allowed: boolean;
	/** Multi-party role-task fields — empty for the harness kinds. */
	gate_id: string;
	/** The run that produced what is being approved — always a job id, for an in-node funnel gate
	 * and a pipeline stage's alike. Link on THIS rather than splitting `gate_id`: the id has two
	 * shapes and a client would have to know which it was holding. */
	run_id: string;
	role: string;
	scope: string;
	rule_index: number | null;
	resolved_by: string;
	/** What the reviewer said when deciding. Relayed to the agent; may be empty. */
	comment: string;
	/** The artifact this decision is about, and which round of the gate it belongs to. A gate
	 * re-opens on a rework loop against a NEW artifact; a decision from an earlier round is kept
	 * and shown but no longer counts toward quorum. */
	artifact_ref: string;
	round: number;
	timestamp: string;
}

/** What a human can decide at a gate. `reject` ENDS the run; `changes-requested` asks for another
 * attempt, re-running the stage with the comment in its input. */
export type DecisionOutcome = "approve" | "changes-requested" | "reject";

/** One role-task of a gate, as reported by GET /pipelines/gate-status. */
export interface RoleTaskItem {
	id: string;
	role: string;
	scope: string;
	rule_index: number | null;
	status: "pending" | "approved" | "rejected" | "changes-requested";
	resolved_by: string;
	comment?: string;
	artifact_ref?: string;
	round?: number;
}

/** A gate's aggregate resolution plus its per-role detail.
 *
 * `quorum_evaluated` says HOW `status` was derived: `true` means the approval engine evaluated the
 * gate's policy (so it matches the decision the runtime gates on); `false` means the policy was not
 * reachable and the server folded the items, which treats every task approving as the bar. The two
 * differ for any quorum other than `all`. */
export interface GateStatusDetail {
	correlation_id: string;
	gate: string;
	status: "approved" | "rejected" | "pending";
	items: RoleTaskItem[];
	quorum_evaluated: boolean;
}

/** The authenticated caller (GET /whoami). Under `mode: "none"` every caller is `anonymous`. */
export interface Whoami {
	client_id: string;
	client_name: string;
	provider: string;
	scopes: string[];
	mode: string;
}

// ---- workspace configuration (Connections) -------------------------------------------------
// The infrastructure half of workspace.yaml. A credential is never returned with its value — see
// packages/runtime/.../_workspace_config.py.

export interface CredentialEntry {
	id: string;
	source: string;
	config: Record<string, string>;
	/** Whether it produces a value right now. An env var nobody exported looks identical to a
	 * working credential in every other view. */
	resolves: boolean;
	/** Whose connection this is. `global` (the default) is set up once and used by every run;
	 * `per-user` resolves to the token of whoever authenticated the run, so its state is a
	 * property of the viewer rather than of the workspace.
	 * See `design/details/per-caller-credential-delegation.md`. */
	identity?: "global" | "per-user";
}

/**
 * One row of `GET /api/oauth/my-credentials` — what the signed-in person has connected.
 *
 * Deliberately not `OAuthCredential`: that carries an `owner` and comes from the operator
 * inventory, which is admin-only because it is a roster. This shape names nobody.
 */
export interface MyCredential {
	credential_id: string;
	source: string;
	identity: "global" | "per-user";
	endpoint: string | null;
	/** Null on a `global` row: that token is not this person's to hold, so neither connected nor
	 * not-connected is true of them. */
	connected: boolean | null;
	scopes: string[];
	expires_at: number | null;
	seconds_remaining: number | null;
	expired: boolean | null;
	/** Skills in the loaded workspace that need this credential (SwarmKit #1007). Explicit from
	 * `skill.requires_credentials`, with a `mcp_tool` server-prefix fallback for catalogue skills
	 * that haven't migrated. Powers the "Used by N skills" chip + disconnect warning. Absent on
	 * older runtimes; readers must default to `[]`. */
	used_by?: { id: string; name: string }[];
}

export interface McpServerEntry {
	id: string;
	transport?: string;
	command?: string[];
	endpoint?: string;
	permission?: string;
	credentials_ref?: string;
	effects?: Record<string, string>;
	[key: string]: unknown;
}

export interface EventSinkEntry {
	sink: string;
	url?: string;
	credentials_ref?: string;
	types?: string[];
}

export interface WorkspaceConfig {
	credentials: CredentialEntry[];
	mcp_servers: McpServerEntry[];
	/** Where the runtime pushes what happened. Replaced `channels` in 1.216.0. */
	events: EventSinkEntry[];
}

export interface ConfigSaveResult {
	saved: boolean;
	entry: string;
	errors?: { code: string; message: string }[];
}

// ---- OAuth (Connections) --------------------------------------------------------------------
// Metadata only — no route returns a token, so no type here can carry one.

export interface OAuthCredential {
	credential_id: string;
	owner: string;
	provider: string;
	endpoint: string;
	scopes: string[];
	expires_at: number | null;
	seconds_remaining: number | null;
	expired: boolean;
	has_refresh_token: boolean;
	refreshed_at: number | null;
}

/** GET /api/a2a/probe — a remote Agent Card, read by the runtime so the browser need not cross
 * origins. `supported: false` carries the reason (404 usually means A2A is off over there). */
export interface A2AProbe {
	supported: boolean;
	detail?: string;
	name?: string;
	description?: string;
	url?: string;
	streaming?: boolean;
	requires_bearer?: boolean;
	/** True when the remote advertises the SwarmKit A2A federation extension — it returns its run
	 * id, token/cost usage and an observability pointer per task (a2a-federation.md). */
	is_swarmkit?: boolean;
	swarmkit?: {
		runtime?: string;
		returns_usage?: boolean;
		returns_observability?: boolean;
		honors_budget?: boolean;
	} | null;
	skills?: { id: string; name: string; description: string }[];
}

/** GET /api/a2a/agents — one row per `agent` skill with a `card_url` (the remote form). */
export interface RemoteAgentEntry {
	id: string;
	name: string;
	card_url: string;
	skill_id: string | null;
	credentials_ref: string | null;
	on_unanswerable: "agent" | "relay" | "abort";
	permission: string;
	effects: string;
	timeout_s: number;
}

export interface OAuthProbe {
	supported: boolean;
	detail?: string;
	issuer?: string;
	authorization_endpoint?: string;
	scopes_supported?: string[];
	supports_registration?: boolean;
}

/** GET /queue/stats — durable job-queue health as a subsystem (queue-observability.md). */
export interface QueueStats {
	queued: number;
	running: number;
	oldest_queued_age_seconds: number;
	queue_wait_p50_seconds: number;
	queue_wait_p95_seconds: number;
	execution_p50_seconds: number;
	execution_p95_seconds: number;
	depth_by_topology: Record<string, number>;
	sample_size: number;
}
