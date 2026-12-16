import type {
	A2AProbe,
	ActivateSkillResult,
	ArchetypeDetail,
	AuditEvent,
	CanaryStatus,
	Comprehension,
	ConfigSaveResult,
	ConversationDetail,
	ConversationListItem,
	DecisionOutcome,
	GateCoverage,
	GateStatusDetail,
	HealthResponse,
	JobListItem,
	JobResponse,
	JobUsage,
	MemoryChange,
	MemoryConfig,
	MemoryItem,
	MemoryQuarantineItem,
	MyCredential,
	OAuthCredential,
	OAuthProbe,
	PersistedJob,
	QueueStats,
	RemoteAgentEntry,
	ReviewGate,
	SagaDetail,
	SagaNodeArtifact,
	SagaSummary,
	SendMessageResponse,
	SkillAddResult,
	SkillCatalogue,
	SkillCheckRow,
	SkillDetail,
	SkillItem,
	StopJobResponse,
	StorageReport,
	SystemReport,
	TopologyDetail,
	TraceSpan,
	TriggerConfig,
	UsageSummary,
	ValidateResponse,
	Whoami,
	WorkspaceConfig,
} from "./types";

import type {
	EvalCaptureProposal,
	EvalCaptureRequest,
	EvalCaptureResult,
	EvalRunDetail,
	EvalRunSummary,
	EvalSet,
	EvalSetListItem,
	EvalSetWriteResult,
} from "./evals";
import { getAccessToken, handleUnauthorized } from "./token-store";

// Relative by default: when the portal is served by `swarmkit serve` itself, API calls resolve
// against the page's own origin — same serve, same workspace, no env var, no CORS. Set
// NEXT_PUBLIC_SWARMKIT_API only for a detached portal pointing at a remote serve.
const BASE = process.env.NEXT_PUBLIC_SWARMKIT_API ?? "";

/** Merge the current bearer (OIDC token or stored API key) into request headers, if any. */
function authHeaders(extra?: Record<string, string>): Record<string, string> {
	const token = getAccessToken();
	return {
		...(extra ?? {}),
		...(token ? { Authorization: `Bearer ${token}` } : {}),
	};
}

/** A 401 on a request we DID authenticate means the token expired/was rejected → trigger re-auth.
 * Guarded on `token` so a pre-auth request never loops the login. */
function on401(status: number): void {
	if (status === 401 && getAccessToken()) handleUnauthorized();
}

async function get<T>(path: string): Promise<T> {
	const res = await fetch(`${BASE}${path}`, { headers: authHeaders() });
	if (!res.ok) {
		on401(res.status);
		const body = await res.text();
		throw new Error(`${res.status} ${res.statusText}: ${body}`);
	}
	return res.json() as Promise<T>;
}

async function send<T>(
	method: "POST" | "PUT" | "DELETE",
	path: string,
	body?: unknown,
): Promise<T> {
	const res = await fetch(`${BASE}${path}`, {
		method,
		headers: authHeaders({ "Content-Type": "application/json" }),
		body: body ? JSON.stringify(body) : undefined,
	});
	if (!res.ok) {
		on401(res.status);
		const text = await res.text();
		throw new Error(`${res.status} ${res.statusText}: ${text}`);
	}
	return res.json() as Promise<T>;
}

/**
 * An eval-set write. A 422 is an answer, not a failure: the body names what did not validate (and
 * serve kept the previous file), so it comes back as `{valid: false, errors}` for the editor to put
 * on its fields rather than as a thrown string.
 */
async function writeEvalSet(
	method: "POST" | "PUT",
	path: string,
	yaml: string,
): Promise<EvalSetWriteResult> {
	const res = await fetch(`${BASE}${path}`, {
		method,
		headers: authHeaders({ "Content-Type": "application/json" }),
		body: JSON.stringify({ yaml }),
	});
	if (res.ok || res.status === 422) {
		return (await res.json()) as EvalSetWriteResult;
	}
	on401(res.status);
	throw new Error(await refusal(res));
}

/** A refused eval request, as one readable line: serve's `detail`, prefixed with the status. */
async function refusal(res: Response): Promise<string> {
	const text = await res.text();
	try {
		const body = JSON.parse(text) as { detail?: unknown };
		if (typeof body.detail === "string") return `${res.status}: ${body.detail}`;
	} catch {
		// not JSON — fall through to the raw text
	}
	return `${res.status} ${res.statusText}: ${text}`;
}

/** Start, stop or resume an eval run. 404/409/422/429 each carry a reason worth showing as-is. */
async function evalAction<T>(path: string): Promise<T> {
	const res = await fetch(`${BASE}${path}`, {
		method: "POST",
		headers: authHeaders({ "Content-Type": "application/json" }),
	});
	if (!res.ok) {
		on401(res.status);
		throw new Error(await refusal(res));
	}
	return res.json() as Promise<T>;
}

/**
 * Capture recorded runs as eval cases. A 422 is an answer — `{code, detail}` saying why the
 * capture could not be proposed (no runs, two topologies, a bad pattern) — so it comes back as a
 * result rather than a thrown string; anything else non-2xx throws.
 */
async function capture(
	path: string,
	body: EvalCaptureRequest,
): Promise<EvalCaptureResult> {
	const res = await fetch(`${BASE}${path}`, {
		method: "POST",
		headers: authHeaders({ "Content-Type": "application/json" }),
		body: JSON.stringify(body),
	});
	if (res.ok) {
		return { ok: true, proposal: (await res.json()) as EvalCaptureProposal };
	}
	if (res.status === 422) {
		const detail = (await res.json()) as { code?: string; detail?: unknown };
		return {
			ok: false,
			code: detail.code ?? "invalid",
			detail:
				typeof detail.detail === "string"
					? detail.detail
					: JSON.stringify(detail.detail),
		};
	}
	on401(res.status);
	throw new Error(await refusal(res));
}

const post = <T>(path: string, body?: unknown) => send<T>("POST", path, body);
// Artifact writes are PUT /api/<kind>/<id> — a POST to those routes 405s (silent save failure).
const put = <T>(path: string, body?: unknown) => send<T>("PUT", path, body);
const del = <T>(path: string) => send<T>("DELETE", path);

export const api = {
	health: () => get<HealthResponse>("/health"),
	storage: () => get<StorageReport>("/storage"),
	system: () => get<SystemReport>("/system"),
	topologies: () => get<string[]>("/topologies"),
	skills: () => get<SkillItem[]>("/skills"),
	archetypes: () => get<string[]>("/archetypes"),
	// Funnel artifacts (design/details/gate-funnel.md). These mirror the topology/skill/archetype
	// CRUD naming. The runtime may not serve them yet — callers treat them best-effort (a failed
	// list leaves the picker empty; a failed save surfaces a "not wired" notice).
	funnels: () => get<string[]>("/funnels"),
	// Contract artifacts (design/details/contract-registry.md) — integration contracts a stage's
	// `locks` reference (a checked, pickable vocabulary instead of free strings). Same best-effort
	// posture as funnels: the CRUD routes may not be wired yet, so callers gate on them.
	contracts: () => get<string[]>("/contracts"),
	validate: () => get<ValidateResponse>("/validate"),
	triggers: () => get<TriggerConfig[]>("/triggers"),
	canary: () => get<CanaryStatus>("/canary"),

	jobs: () => get<JobListItem[]>("/jobs"),
	queueStats: () => get<QueueStats>("/queue/stats"),
	/** Durable job rows. `/jobs` is the in-memory store — this is what survives a restart. */
	/** Every recorded run, or just one pipeline run's stages when `correlationId` is given. */
	jobsHistory: (correlationId?: string) =>
		get<PersistedJob[]>(
			correlationId
				? `/jobs/history?correlation_id=${encodeURIComponent(correlationId)}`
				: "/jobs/history",
		),
	job: (id: string) => get<JobResponse>(`/jobs/${id}`),
	/**
	 * Ask a running job to stop at its next agent boundary
	 * (design/details/stopping-a-run.md). Not a kill: the run keeps everything it has already done
	 * and is resumable, and a call in flight finishes first — the UI says so rather than implying
	 * the job is dead, because an operator who believes that and starts a replacement gets two runs
	 * writing the same artifacts.
	 */
	stopJob: (id: string) => post<StopJobResponse>(`/jobs/${id}/stop`),
	/** Continue a job parked on a gate (`deferred`) or stopped by a human (`stopped`). */
	resumeJob: (id: string) => post<JobResponse>(`/jobs/${id}/resume`),
	jobUsage: (id: string) => get<JobUsage>(`/usage/${id}`),
	jobStreamUrl: (id: string) => `${BASE}/jobs/${id}/stream`,

	schema: (artifactType: string) =>
		get<Record<string, unknown>>(`/api/schema/${artifactType}`),

	runTrace: (id: string) => get<TraceSpan>(`/observability/runs/${id}/trace`),
	audit: (
		params: { run_id?: string; agent_id?: string; limit?: number } = {},
	) => {
		const q = new URLSearchParams();
		if (params.run_id) q.set("run_id", params.run_id);
		if (params.agent_id) q.set("agent_id", params.agent_id);
		if (params.limit) q.set("limit", String(params.limit));
		const qs = q.toString();
		return get<AuditEvent[]>(`/audit${qs ? `?${qs}` : ""}`);
	},

	/**
	 * Start a run.
	 *
	 * `attachments` puts files in front of the entry agent — `{path}` workspace-relative, or
	 * `{data}` base64. There is deliberately no type field: the server reads the media type from
	 * the bytes, and sending one is a 422. A bad path is refused on this request rather than
	 * becoming a job that fails, so a job id here means the file was readable.
	 * See `design/details/images-on-both-executors.md`.
	 */
	run: (
		topology: string,
		input: string,
		maxSteps = 10,
		attachments: Array<{
			path?: string;
			data?: string;
			name?: string;
			handling?: "preprocess" | "native";
		}> = [],
	) =>
		post<JobResponse>(`/run/${topology}`, {
			input,
			max_steps: maxSteps,
			...(attachments.length > 0 ? { attachments } : {}),
		}),

	canaryPromote: (topology: string, version: string) =>
		post<{ promoted: boolean }>(`/canary/${topology}/promote`, {
			version,
		}),
	canaryRollback: (topology: string) =>
		post<{ rolled_back: boolean }>(`/canary/${topology}/rollback`),

	reviewPending: (params: { kind?: string; gate_id?: string } = {}) => {
		const q = new URLSearchParams();
		if (params.kind) q.set("kind", params.kind);
		if (params.gate_id) q.set("gate_id", params.gate_id);
		const suffix = q.toString() ? `?${q}` : "";
		return get<ReviewGate[]>(`/review${suffix}`);
	},
	reviewApprove: (id: string, comment = "") =>
		post<ReviewGate>(`/review/${id}/approve`, { comment }),
	reviewReject: (id: string, comment = "") =>
		post<ReviewGate>(`/review/${id}/reject`, { comment }),
	/** Not this call, but something like it: the agent is told what to change and its next call is
	 * reviewed again. The comment is required (the server answers 422 without one). */
	reviewRequestChanges: (id: string, comment: string) =>
		post<ReviewGate>(`/review/${id}/request-changes`, { comment }),
	reviewAnswer: (id: string, answer: string, comment = "") =>
		post<ReviewGate>(`/review/${id}/answer`, { answer, comment }),
	/** Resolve a multi-party role-task. Deliberately takes no identity: the resolver is the
	 * authenticated session, and the server rejects a body-supplied one. */
	reviewResolve: (id: string, outcome: DecisionOutcome, comment = "") =>
		post<ReviewGate>(`/review/${id}/resolve`, { outcome, comment }),
	whoami: () => get<Whoami>("/whoami"),

	conversations: () => get<ConversationListItem[]>("/conversations"),
	conversation: (id: string) => get<ConversationDetail>(`/conversations/${id}`),
	createConversation: (topology: string) =>
		post<{ id: string; topology: string }>("/conversations", { topology }),
	sendMessageStream: (
		conversationId: string,
		message: string,
		onProgress: (text: string) => void,
	): Promise<SendMessageResponse & { events?: unknown[] }> =>
		new Promise((resolve, reject) => {
			fetch(`${BASE}/conversations/${conversationId}/messages`, {
				method: "POST",
				headers: authHeaders({ "Content-Type": "application/json" }),
				body: JSON.stringify({ message }),
			})
				.then((res) => {
					if (!res.ok) {
						res.text().then((t) => reject(new Error(`${res.status}: ${t}`)));
						return;
					}
					const reader = res.body?.getReader();
					if (!reader) {
						reject(new Error("No response body"));
						return;
					}
					const decoder = new TextDecoder();
					let buffer = "";

					function pump(): void {
						reader?.read().then(({ done, value }) => {
							if (done) return;
							buffer += decoder.decode(value, { stream: true });
							const lines = buffer.split("\n");
							buffer = lines.pop() ?? "";
							for (const line of lines) {
								if (!line.startsWith("data: ")) continue;
								try {
									const data = JSON.parse(line.slice(6));
									if (data.type === "progress") {
										onProgress(data.text);
									} else if (data.type === "done") {
										resolve(data);
									} else if (data.type === "error") {
										reject(new Error(data.error));
									}
								} catch {
									// skip malformed lines
								}
							}
							pump();
						});
					}
					pump();
				})
				.catch(reject);
		}),

	usage: () => get<UsageSummary>("/usage"),

	topologyDetail: (id: string) => get<TopologyDetail>(`/api/topologies/${id}`),
	topologyYaml: (id: string) =>
		get<{ yaml: string }>(`/api/topologies/${id}/yaml`),
	archetypeDetail: (id: string) =>
		get<ArchetypeDetail>(`/api/archetypes/${id}`),
	// Through the client, like every other read: the skill and archetype editors fetched their
	// YAML with a bare `fetch`, which carries no API key — on an authenticated serve the editor
	// opened on a blank document and offered to save it.
	archetypeYaml: (id: string) =>
		get<{ yaml: string }>(`/api/archetypes/${id}/yaml`),
	skillYaml: (id: string) => get<{ yaml: string }>(`/api/skills/${id}/yaml`),
	// The catalogue and the `swarmkit skill` verbs over HTTP (design/details/skill-registry.md).
	skillCatalogue: (q = "", refresh = false) =>
		get<SkillCatalogue>(
			`/api/skill-catalogue?${new URLSearchParams({ q, refresh: String(refresh) })}`,
		),
	addSkill: (ref: string, dryRun: boolean) =>
		post<SkillAddResult>("/api/skills/add", { ref, dry_run: dryRun }),
	importSkill: (text: string, origin: string, dryRun: boolean) =>
		post<{ path: string; skill: unknown; written: boolean }>(
			"/api/skills/import",
			{
				text,
				origin,
				dry_run: dryRun,
			},
		),
	checkSkills: () => get<SkillCheckRow[]>("/api/skills/check"),
	skillDetail: (id: string) => get<SkillDetail>(`/api/skills/${id}`),
	/** POST /api/skills/{id}/activate — preflight for a skill (SwarmKit #1012). 409 is a
	 * legitimate response (the caller is missing a credential), not an error, so a bespoke
	 * fetch here rather than the throw-on-non-2xx `post` helper. */
	activateSkill: async (id: string): Promise<ActivateSkillResult> => {
		const res = await fetch(
			`${BASE}/api/skills/${encodeURIComponent(id)}/activate`,
			{
				method: "POST",
				headers: authHeaders({ "Content-Type": "application/json" }),
			},
		);
		if (res.status === 200) {
			const body = (await res.json()) as {
				skill_id: string;
				requires_credentials: string[];
			};
			return { ok: true, requiresCredentials: body.requires_credentials };
		}
		if (res.status === 409) {
			const body = (await res.json()) as {
				detail: {
					error: string;
					missing: {
						credential_id: string;
						issuer?: string;
						setup_topology?: string;
					}[];
				};
			};
			return { ok: false, missing: body.detail.missing };
		}
		if (res.status === 404) {
			throw new Error("skill not found");
		}
		on401(res.status);
		throw new Error(`${res.status} ${res.statusText}: ${await res.text()}`);
	},
	saveTopology: (id: string, yaml: string, dryRun = false) =>
		put<{ valid: boolean; errors?: { code: string; message: string }[] }>(
			`/api/topologies/${id}`,
			{ yaml, dry_run: dryRun },
		),
	saveSkill: (id: string, yaml: string) =>
		put<{ valid: boolean; errors?: { code: string; message: string }[] }>(
			`/api/skills/${id}`,
			{ yaml },
		),
	saveArchetype: (id: string, yaml: string) =>
		put<{ valid: boolean; errors?: { code: string; message: string }[] }>(
			`/api/archetypes/${id}`,
			{ yaml },
		),
	workspaceConfig: () => get<WorkspaceConfig>("/api/workspace/config"),
	/** The operator inventory — every owner's stored tokens. Admin-scoped: it is a roster. */
	oauthCredentials: () =>
		get<{ credentials: OAuthCredential[] }>("/api/oauth/credentials"),
	/**
	 * What the signed-in person has connected, and nothing about anyone else.
	 *
	 * A different endpoint rather than `oauthCredentials` filtered here: a filter in the browser
	 * has already received the roster it declines to draw. This one takes no owner — the server
	 * derives it from the authenticated identity
	 * (`design/details/per-caller-credential-delegation.md`).
	 */
	myCredentials: () =>
		get<{ owner: string; credentials: MyCredential[] }>(
			"/api/oauth/my-credentials",
		),
	a2aProbe: (cardUrl: string) =>
		get<A2AProbe>(`/api/a2a/probe?card_url=${encodeURIComponent(cardUrl)}`),
	remoteAgents: () => get<RemoteAgentEntry[]>("/api/a2a/agents"),
	oauthProbe: (endpoint: string) =>
		get<OAuthProbe>(`/auth/mcp/probe?endpoint=${encodeURIComponent(endpoint)}`),
	oauthLogin: (credentialId: string, endpoint: string) =>
		post<{ authorization_url: string; state: string }>("/api/oauth/login", {
			credential_id: credentialId,
			endpoint,
		}),
	oauthDisconnect: (credentialId: string) =>
		del<{ deleted: boolean; revoked_upstream?: boolean; detail?: string }>(
			`/api/oauth/credentials/${credentialId}`,
		),
	saveConfigEntry: (
		section: string,
		id: string,
		value: Record<string, unknown>,
	) => put<ConfigSaveResult>(`/api/workspace/config/${section}/${id}`, value),
	deleteConfigEntry: (section: string, id: string) =>
		del<ConfigSaveResult>(`/api/workspace/config/${section}/${id}`),
	funnelYaml: (id: string) => get<{ yaml: string }>(`/api/funnels/${id}/yaml`),
	saveFunnel: (id: string, yaml: string) =>
		put<{ valid: boolean; errors?: { code: string; message: string }[] }>(
			`/api/funnels/${id}`,
			{ yaml },
		),
	getComprehension: (fastApproveSeconds?: number) =>
		get<Comprehension>(
			fastApproveSeconds != null
				? `/comprehension?fast_approve_seconds=${fastApproveSeconds}`
				: "/comprehension",
		),
	contractYaml: (id: string) =>
		get<{ yaml: string }>(`/api/contracts/${id}/yaml`),
	saveContract: (id: string, yaml: string) =>
		put<{ valid: boolean; errors?: { code: string; message: string }[] }>(
			`/api/contracts/${id}`,
			{ yaml },
		),
	/** Rebuild the runtime from disk. Returns the workspace's validation AFTER the attempt — and
	 * note a failed reload leaves the PREVIOUS runtime serving, so `valid: false` means the change
	 * on disk is not live rather than that a broken config is. */
	reloadWorkspace: () => post<ValidateResponse>("/api/reload"),

	// Eval sets and eval runs (design/details/eval-on-serve.md). The same EvalService and store
	// `swarmkit eval` uses, so a run started here lists on the CLI and the reverse.
	evalSets: () => get<EvalSetListItem[]>("/api/evals"),
	evalSet: (id: string) => get<EvalSet>(`/api/evals/${encodeURIComponent(id)}`),
	evalSetYaml: (id: string) =>
		get<{ yaml: string }>(`/api/evals/${encodeURIComponent(id)}/yaml`),
	saveEvalSet: (id: string, yaml: string) =>
		writeEvalSet("PUT", `/api/evals/${encodeURIComponent(id)}`, yaml),
	createEvalSet: (yaml: string) => writeEvalSet("POST", "/api/evals", yaml),
	deleteEvalSet: (id: string) =>
		del<{ deleted: boolean; id: string }>(
			`/api/evals/${encodeURIComponent(id)}`,
		),
	evalRuns: (setId?: string, limit = 20) => {
		const q = new URLSearchParams({ limit: String(limit) });
		if (setId) q.set("set", setId);
		return get<EvalRunSummary[]>(`/evals/runs?${q}`);
	},
	evalRun: (id: string) =>
		get<EvalRunDetail>(`/evals/runs/${encodeURIComponent(id)}`),
	/** 202 with the new run's id; the cases are scored in the background — poll `evalRun`. */
	runEvalSet: (id: string) =>
		evalAction<{ eval_run_id: string; status: string; eval_set_id: string }>(
			`/evals/${encodeURIComponent(id)}/run`,
		),
	/** Stops after the case in flight finishes; the run stays resumable. */
	stopEvalRun: (id: string) =>
		evalAction<{ eval_run_id: string; stop_requested: boolean }>(
			`/evals/runs/${encodeURIComponent(id)}/stop`,
		),
	/** What capturing these runs would add — writes nothing (the `read` tier). */
	previewEvalCapture: (body: EvalCaptureRequest) =>
		capture("/evals/capture", body),
	/** Capture and write the set, through the validated eval-set write (`admin`). */
	writeEvalCapture: (body: EvalCaptureRequest) =>
		capture("/api/evals/capture", body),
	/** Continues on the same row from the cases with no result, against the set as first run. */
	resumeEvalRun: (id: string) =>
		evalAction<{ eval_run_id: string; status: string; eval_set_id: string }>(
			`/evals/runs/${encodeURIComponent(id)}/resume`,
		),

	// Governed memory (design/details/governed-memory.md) — the same store `swarmkit memory` uses.
	// The effective `memory` block — on/off, reader/writer settings, which bindings are the
	// workspace's own (design/details/memory-by-default.md). Read-only.
	memoryConfig: () => get<MemoryConfig>("/memory/config"),
	searchMemory: (query = "", type?: string, limit = 100) => {
		const p = new URLSearchParams({ query, limit: String(limit) });
		if (type) p.set("type", type);
		return get<{ memories: MemoryItem[] }>(`/memory?${p.toString()}`);
	},
	getMemoryItem: (subject: string, attribute: string, history = true) => {
		const p = new URLSearchParams({
			subject,
			attribute,
			history: String(history),
		});
		return get<{ current: MemoryItem | null; history: MemoryChange[] }>(
			`/memory/item?${p.toString()}`,
		);
	},
	listQuarantine: (status = "pending") =>
		get<{ quarantine: MemoryQuarantineItem[] }>(
			`/memory/quarantine?status=${status}`,
		),
	resolveQuarantine: (id: number, resolvedBy: string, accept: boolean) =>
		post<{
			resolved: boolean;
			accepted: boolean;
			outcome: { op: string; value: string } | null;
		}>(`/memory/quarantine/${id}/resolve`, { resolved_by: resolvedBy, accept }),
};
