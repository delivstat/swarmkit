/* eslint-disable */
/* biome-ignore-all */
// This file is generated from the canonical JSON Schema. Do not edit by hand.
// Regenerate with: just schema-codegen-ts
/**
 * Deployment-level config: identity, governance, model providers, MCP registry, storage.
 * See design §9.3 and design/details/workspace-schema-v1.md.
 */
export interface SwarmKitWorkspace {
    apiVersion: APIVersion;
    /**
     * What a `strict` call does while it waits for a person. See
     * design/details/resumable-approvals.md.
     */
    approvals?: Approvals;
    /**
     * Controls whether the bundled swarmkit:author:* topologies are exposed by `swarmkit serve`
     * for this workspace. Default: not exposed. An exposed authoring topology lets any chat
     * client that can reach the serve process propose writes to this workspace via the
     * IAM-scoped write-file skill — operators opt in explicitly. See
     * design/details/author-bundled-workspace.md.
     */
    authoring?: Authoring;
    /**
     * Local command packs — the sibling of `mcp_servers` for capabilities that already exist as
     * binaries and would otherwise need a wrapper server written for them.
     */
    command_packs?: CommandPackElement[];
    /**
     * Which accounts a chat may add, beyond those `credentials` declares
     * (design/details/connect-in-chat.md §4). Nothing is offered unless listed here.
     */
    connections?:         Connections;
    context_compression?: ContextCompression;
    credentials?:         { [key: string]: CredentialValue };
    /**
     * Disposable desktops agents may create, operate and destroy through `swarmkit
     * desktop-server` (design/details/disposable-desktops.md). Agents pick a profile by id;
     * everything else about the desktop is declared here. With `authoring`, agents may also
     * propose their own profiles within its limits (design/details/agent-designed-desktops.md).
     */
    desktops?: Desktops;
    /**
     * Workspace-wide eval settings (design/details/eval-capture.md).
     */
    evals?: Evals;
    /**
     * Push what happened to an application. The durable read is `GET /events`; these sinks save
     * it polling.
     */
    events?: EventElement[];
    /**
     * How the runtime behaves when a gate is satisfied. See
     * design/details/extracting-the-channels.md.
     */
    gates?:      Gates;
    governance?: Governance;
    identity?:   SwarmKitWorkspaceIdentity;
    kind:        Kind;
    /**
     * Knowledge bases agents can search and propose to (design/details/knowledge-bases.md).
     * Each base is an OKF bundle plus a rebuildable index, or an external store through an
     * adapter.
     */
    knowledge?:   KnowledgeBases;
    mcp_servers?: MCPServerElement[];
    /**
     * Workspace memory (design/details/memory-by-default.md). Absent means enabled with
     * defaults: memory-reader runs before every agent and memory-writer after, and the
     * governed-memory / memory-reconcile skills are bundled so curated memory exists. A
     * memory-reader or memory-writer bound explicitly under governance.decision_skills is used
     * as written. enabled: false switches off everything automatic (no auto-bindings, no
     * bundled skills); what the workspace wires explicitly still works, and an explicit
     * memory-reader/-writer binding next to enabled: false is a resolution error.
     */
    memory?:          Memory;
    metadata:         Metadata;
    model_providers?: ModelProviderElement[];
    organisation?:    Organisation;
    planning?:        Planning;
    server?:          Server;
    storage?:         Storage;
    synthesis?:       Synthesis;
    team?:            Organisation;
}

export type APIVersion = "swarmkit/v1";

/**
 * What a `strict` call does while it waits for a person. See
 * design/details/resumable-approvals.md.
 */
export interface Approvals {
    /**
     * How long the call waits in place for an answer before the run parks (or, where it can't
     * park, is denied). 60 suits someone answering on the Gates page or in the CLI; 0 parks at
     * once, which suits unattended runs. A run started from an AG-UI chat parks at once
     * whenever it can park, since its answer comes from the chat's card.
     */
    inline_wait_seconds?: number;
    /**
     * Park the run when nobody answers inline, and resume it at the same call once the review
     * item is resolved. Off: an unanswered call is denied after the inline wait, as before
     * 1.276.
     */
    park?: boolean;
}

/**
 * Controls whether the bundled swarmkit:author:* topologies are exposed by `swarmkit serve`
 * for this workspace. Default: not exposed. An exposed authoring topology lets any chat
 * client that can reach the serve process propose writes to this workspace via the
 * IAM-scoped write-file skill — operators opt in explicitly. See
 * design/details/author-bundled-workspace.md.
 */
export interface Authoring {
    /**
     * When true, GET /topologies lists swarmkit:author:topology, :skill, :archetype,
     * :mcp-server and :init alongside the workspace's own topologies, and AG-UI run requests
     * for those ids are accepted. The SWARMKIT_AUTHOR_EXPOSE env var overrides to true for all
     * workspaces (useful for a dev loop).
     */
    expose?: boolean;
}

/**
 * A named set of local commands exposed to skills through `implementation.type: command`.
 * Governed exactly as an mcp_server is — the pack carries the permission tier, the skill
 * carries `iam.required_scopes`.
 */
export interface CommandPackElement {
    commands:         CommandElement[];
    credentials_ref?: string;
    /**
     * Working directory. Supports ${VAR} expansion. Defaults to workspace root.
     */
    cwd?:         string;
    description?: string;
    /**
     * Environment for every command in the pack. Supports ${VAR} expansion and
     * `{credential.<ref>}` resolved against `credentials_ref`. This is the only place a secret
     * may reach a command.
     */
    env?: { [key: string]: string };
    id:   string;
    /**
     * Combined stdout+stderr ceiling. Exceeding it fails the call rather than truncating, since
     * a truncated result read as complete is the worse outcome.
     */
    max_output_bytes?: number;
    /**
     * Governance permission tier for this pack's commands, matching mcp_server. open: skip
     * governance checks. cautious (default): reads auto-approved, writes go through governance.
     * strict: all calls require explicit approval. readonly: every command declaring `effects:
     * write` is denied.
     */
    permission?: Permission;
    /**
     * Per-command tier overrides. Keys are command ids.
     */
    permission_overrides?: { [key: string]: Permission };
    requires?:             RequireElement[];
    /**
     * Per-command timeout overrides in seconds. Keys are command ids.
     */
    timeout_overrides?: { [key: string]: number };
    /**
     * Pack default. A command with no ceiling can take a run down with it, so an omitted value
     * means the built-in default, never unbounded.
     */
    timeout_seconds?: number;
}

/**
 * A single command in a pack. `argv` is executed directly — there is no shell, so a
 * substituted value can never become an argument or an operator.
 */
export interface CommandElement {
    /**
     * argv, executed with no shell. `{name}` placeholders are filled from the skill's declared
     * inputs and are always passed as exactly one argument, never re-parsed. `{credential.*}`
     * is rejected here — secrets reach a command through the pack's `env` only, so they cannot
     * be model-placed, cannot appear in an audit line, and cannot be read from `ps`.
     */
    argv:         string[];
    description?: string;
    /**
     * Whether this command changes anything. Not inferrable from the binary — `curl` POSTs and
     * `jq` takes `-i` — so the pack author declares it. Undeclared means `write`, so an
     * unclassified command fails closed. `permission: readonly` denies every `write` command.
     */
    effects?: Effects;
    id:       string;
    output?:  Output;
}

/**
 * Whether this command changes anything. Not inferrable from the binary — `curl` POSTs and
 * `jq` takes `-i` — so the pack author declares it. Undeclared means `write`, so an
 * unclassified command fails closed. `permission: readonly` denies every `write` command.
 */
export type Effects = "read" | "write";

export interface Output {
    parse?: Parse;
}

export type Parse = "text" | "json" | "lines";

/**
 * Governance permission tier for this pack's commands, matching mcp_server. open: skip
 * governance checks. cautious (default): reads auto-approved, writes go through governance.
 * strict: all calls require explicit approval. readonly: every command declaring `effects:
 * write` is denied.
 *
 * Governance permission tier for this server's tools. open: skip governance checks.
 * cautious (default): reads auto-approved, writes go through governance. strict: all calls
 * require explicit approval. readonly: write operations denied.
 */
export type Permission = "open" | "cautious" | "strict" | "readonly";

/**
 * A binary this pack needs, checked at workspace load rather than at run time. A topology
 * that only runs where a binary happens to exist is less portable data than one that does
 * not, and the failure should name the binary rather than surface as an exec error mid-run.
 */
export interface RequireElement {
    binary: string;
    /**
     * Constraint such as '>=1.7', compared against the binary's --version output. An
     * unparseable version is a load error, not a silent pass.
     */
    version?: string;
}

/**
 * Which accounts a chat may add, beyond those `credentials` declares
 * (design/details/connect-in-chat.md §4). Nothing is offered unless listed here.
 */
export interface Connections {
    /**
     * Skill-catalogue bundle ids a person may add from the chat. `connections-list` offers the
     * ones not yet in the workspace, in the category asked for; adding one needs a person with
     * `serve:admin` to approve it, and grants the bundle to the agent that asked.
     */
    addable?: string[];
    /**
     * A desktop profile (one of `desktops.profiles`) the chat may fall back to when no
     * connection fits what the person asked for (design/details/connect-in-chat.md §4, 6b).
     * `connections-list` lists it last; the agent works the desktop itself, through the desktop
     * skills its topology grants.
     */
    desktop?: string;
}

/**
 * Opt-in read-side compression of bulk tool/MCP output before it re-enters an agent's
 * context. Off by default. Never applied to the audit log or the inter-agent contract. Env
 * vars SWARMKIT_CONTEXT_COMPRESSION and SWARMKIT_CONTEXT_COMPRESSION_MIN_BYTES override the
 * default per deployment. See design/details/context-compression.md.
 */
export interface ContextCompression {
    backend?:       ContextCompressionBackend;
    backend_class?: string;
    min_bytes?:     number;
    /**
     * Per-surface rules matched by tool-name and/or server-id glob. The first override that
     * matches wins; otherwise the top-level backend/min_bytes apply.
     */
    overrides?: OverrideElement[];
}

/**
 * Compression backend. off (default): no compression. columnar: built-in lossless JSON
 * minify + array-of-uniform-dicts rewrite to {columns, rows}. headtail: reversible-lossy —
 * keep head+tail, elide the middle, recallable via the context_retrieve tool (for
 * lossy-tolerant surfaces like logs). plugin: a custom ContextCompressor named by
 * backend_class.
 */
export type ContextCompressionBackend = "off" | "columnar" | "headtail" | "plugin";

/**
 * A per-surface compression rule. At least one of match / match_server is required.
 */
export interface OverrideElement {
    backend?:       ContextCompressionBackend;
    backend_class?: string;
    /**
     * Glob matched against the tool/skill name (e.g. 'get-logs', 'frigate*').
     */
    match?: string;
    /**
     * Glob matched against the MCP server id backing the tool (e.g. 'frigate', 'logs-*').
     */
    match_server?: string;
    min_bytes?:    number;
}

export interface CredentialValue {
    /**
     * What kind of account this is, e.g. `mail`, `calendar`, `files`, or a list when one
     * account is several (Outlook: `[mail, calendar]`). A credential with a category is one a
     * person connects for themselves: `swarmkit connections-server` lists it, so an agent asked
     * to "check my mail" can find the mail accounts the workspace offers and which are
     * connected. Credentials without one (machine tokens) are not listed.
     */
    category?: Category;
    /**
     * Provider-specific configuration. Runtime validates shape per source.
     */
    config: { [key: string]: any };
    /**
     * Whose connection this is. `global` (the default) is set up once and used by every run — a
     * machine token, a fileshare credential. `per-user` resolves to the token belonging to the
     * authenticated caller of each run, so one deployed agent serves a whole organisation
     * against per-person services. `per-user` requires a source that can key a secret by owner
     * (today: `oauth`), an authenticated caller (so not `auth: none`, not the CLI, not a
     * trigger), and no literal `config.owner`. See
     * design/details/per-caller-credential-delegation.md.
     */
    identity?: IdentityEnum;
    /**
     * What a person reads for this connection, e.g. `Gmail` or `Outlook`. A chat's sign-in card
     * and `connections_list` show it; without one they show the credential's name. See
     * design/details/connect-in-chat.md.
     */
    label?: string;
    /**
     * Required when source=plugin. Names the registered SecretsProvider.
     */
    provider_id?: string;
    /**
     * Which SecretsProvider resolves this credential. `oauth` resolves through the runtime's
     * token store: the value is obtained by logging in once from the portal or CLI, and
     * refreshed automatically at the point of use — see design/details/mcp-oauth.md and
     * credential-service.md. `stored` is a secret (an API key, an app password) a person enters
     * once, from the chat's card or `PUT /api/connect/{credential}/secret`; kept encrypted in
     * the same store as OAuth tokens, per owner, so it works with `identity: per-user`.
     * `config.hint` tells the person where to find it. See design/details/connect-in-chat.md §5.
     */
    source: Source;
}

/**
 * What kind of account this is, e.g. `mail`, `calendar`, `files`, or a list when one
 * account is several (Outlook: `[mail, calendar]`). A credential with a category is one a
 * person connects for themselves: `swarmkit connections-server` lists it, so an agent asked
 * to "check my mail" can find the mail accounts the workspace offers and which are
 * connected. Credentials without one (machine tokens) are not listed.
 */
export type Category = string[] | string;

/**
 * Whose connection this is. `global` (the default) is set up once and used by every run — a
 * machine token, a fileshare credential. `per-user` resolves to the token belonging to the
 * authenticated caller of each run, so one deployed agent serves a whole organisation
 * against per-person services. `per-user` requires a source that can key a secret by owner
 * (today: `oauth`), an authenticated caller (so not `auth: none`, not the CLI, not a
 * trigger), and no literal `config.owner`. See
 * design/details/per-caller-credential-delegation.md.
 */
export type IdentityEnum = "global" | "per-user";

/**
 * Which SecretsProvider resolves this credential. `oauth` resolves through the runtime's
 * token store: the value is obtained by logging in once from the portal or CLI, and
 * refreshed automatically at the point of use — see design/details/mcp-oauth.md and
 * credential-service.md. `stored` is a secret (an API key, an app password) a person enters
 * once, from the chat's card or `PUT /api/connect/{credential}/secret`; kept encrypted in
 * the same store as OAuth tokens, per owner, so it works with `identity: per-user`.
 * `config.hint` tells the person where to find it. See design/details/connect-in-chat.md §5.
 */
export type Source = "env" | "file" | "oauth" | "stored" | "hashicorp-vault" | "aws-secrets-manager" | "gcp-secret-manager" | "azure-key-vault" | "plugin";

/**
 * Disposable desktops agents may create, operate and destroy through `swarmkit
 * desktop-server` (design/details/disposable-desktops.md). Agents pick a profile by id;
 * everything else about the desktop is declared here. With `authoring`, agents may also
 * propose their own profiles within its limits (design/details/agent-designed-desktops.md).
 */
export interface Desktops {
    /**
     * Lets agents propose their own desktop profiles with desktop_profile_propose, within these
     * limits (design/details/agent-designed-desktops.md §1). Packages aren't limited: every one
     * is listed on the approval card and audited with its installed version. Creating a desktop
     * from an agent's profile waits for the person the run acts for the first time they use it,
     * and only that person can approve it. Unset: agents can't propose profiles.
     */
    authoring?: DesktopsAuthoring;
    /**
     * Desktops running at once across the workspace. A create past it is refused, not queued.
     */
    max_concurrent?: number;
    /**
     * Profiles written here. May be empty when `authoring` lets agents propose them.
     */
    profiles?: Profile[];
}

/**
 * Lets agents propose their own desktop profiles with desktop_profile_propose, within these
 * limits (design/details/agent-designed-desktops.md §1). Packages aren't limited: every one
 * is listed on the approval card and audited with its installed version. Creating a desktop
 * from an agent's profile waits for the person the run acts for the first time they use it,
 * and only that person can approve it. Unset: agents can't propose profiles.
 */
export interface DesktopsAuthoring {
    /**
     * Actions that always wait for a person on an agent profile's desktops, whatever it asks
     * for. Creating one is handled separately: it always waits the first time each person uses
     * the profile.
     */
    approve_at_least?: ApproveAtLeast[];
    /**
     * The only base images an agent's profile may use (Debian or Ubuntu: the desktop layer is
     * installed with apt).
     */
    bases?: string[];
    /**
     * Maxima. A proposal's own limits above these are lowered to them, and it's told.
     */
    limits?: AuthoringLimits;
    /**
     * The network modes an agent's profile may choose. `host` is never allowed unless listed
     * here.
     */
    network?: Network[];
    /**
     * Credentials (ids in `credentials`) an agent's profile may list for desktop_type_secret.
     */
    secrets?: string[];
}

export type ApproveAtLeast = "click" | "type" | "key" | "scroll" | "destroy";

/**
 * Maxima. A proposal's own limits above these are lowered to them, and it's told.
 */
export interface AuthoringLimits {
    cpus?:        number;
    memory_mb?:   number;
    ttl_seconds?: number;
}

/**
 * `deny`: no network at all. `allowlist`: only the hosts in `allow`, through the executor
 * sandbox's egress proxy. `internet`: any public website on ports 80 and 443, through a
 * proxy that refuses private, loopback, link-local (cloud metadata included) and other
 * non-public addresses, checked on the address a name resolves to; `allow` doesn't apply.
 * `host`: the host's own network (its routes, DNS and VPN, every port), with no isolation
 * from it; `allow` doesn't apply, and creating one needs a person's approval unless
 * `approve:` says otherwise.
 */
export type Network = "deny" | "allowlist" | "internet" | "host";

/**
 * What a desktop may be. The agent names the profile; it never passes an image, a mount or
 * a network rule.
 */
export interface Profile {
    /**
     * Lets agents propose their own stacks with desktop_stack_propose (desktop-stacks.md §3).
     * Creating a desktop from one always waits for a person, who sees every file; privileges,
     * capabilities, devices, host namespaces, outside mounts and unpinned images are refused.
     * Not with network: host.
     */
    agent_stacks?: AgentStacks;
    /**
     * Hosts reachable when `network: allowlist`.
     */
    allow?: string[];
    /**
     * Actions on desktops of this profile that wait for a person's approval, like `permission:
     * strict` for those tools only: `create` for desktop_create with this profile, the rest for
     * calls to a desktop of it. Raises a call to strict; never lowers the server's own tier.
     * Unset, a profile whose network isn't `deny` defaults to [create]; set it (even to []) to
     * choose. See design/details/resumable-approvals.md §6.
     */
    approve?: Approve[];
    /**
     * `container` (docker or podman). A VM backend is planned.
     */
    backend?: ProfileBackend;
    /**
     * Shown to the agent in desktop_create's profile list: say what is installed and what the
     * desktop is for.
     */
    description: string;
    /**
     * Copied in when the desktop starts. Never a bind mount.
     */
    files?:  File[];
    id:      string;
    image?:  Image;
    limits?: ProfileLimits;
    /**
     * `deny`: no network at all. `allowlist`: only the hosts in `allow`, through the executor
     * sandbox's egress proxy. `internet`: any public website on ports 80 and 443, through a
     * proxy that refuses private, loopback, link-local (cloud metadata included) and other
     * non-public addresses, checked on the address a name resolves to; `allow` doesn't apply.
     * `host`: the host's own network (its routes, DNS and VPN, every port), with no isolation
     * from it; `allow` doesn't apply, and creating one needs a person's approval unless
     * `approve:` says otherwise.
     */
    network?: Network;
    /**
     * What happens to a desktop when a person rejects one of its calls, or nobody answers in
     * time. `keep`: it stays and the agent can try something else. `destroy`: it is destroyed
     * and the agent is told. `stop`: the whole run stops and its desktops are destroyed. A
     * change request always keeps it, for the retry. See design/details/resumable-approvals.md
     * §3.
     */
    on_reject?: OnReject;
    screen?:    Screen;
    /**
     * Credentials (ids in `credentials`) `desktop_type_secret` may type on desktops of this
     * profile, for signing in to a site (design/details/connect-in-chat.md §4, 6c). The runtime
     * resolves the value for whoever is asking and the model never sees it; every use waits for
     * a person's approval. Any credential not listed is refused.
     */
    secrets?: string[];
    /**
     * A compose file the desktop comes up with by default: the desktop plus the services it
     * needs (desktop-stacks.md §2). Every service's networks are replaced by the profile's, and
     * the stack goes with the desktop. Not with network: host.
     */
    stack?: PurpleStack;
    /**
     * Other compose files a desktop_create call may name (a skill pins one with
     * implementation.arguments). A stack not listed here or in stack is refused.
     */
    stacks?: StackElement[];
    /**
     * Programs started when the desktop starts, each an argv: [[mousepad]]. Never a shell.
     */
    start?: Array<string[]>;
}

/**
 * Lets agents propose their own stacks with desktop_stack_propose (desktop-stacks.md §3).
 * Creating a desktop from one always waits for a person, who sees every file; privileges,
 * capabilities, devices, host namespaces, outside mounts and unpinned images are refused.
 * Not with network: host.
 */
export interface AgentStacks {
    /**
     * Whether an agent's stack may build images from Dockerfiles it proposes.
     */
    build?: boolean;
    /**
     * The only images an agent's stack may run, exactly as written (pin them by digest:
     * name@sha256:…).
     */
    images?: string[];
}

export type Approve = "create" | "click" | "type" | "key" | "scroll" | "destroy";

/**
 * `container` (docker or podman). A VM backend is planned.
 */
export type ProfileBackend = "container";

export interface File {
    /**
     * A file inside the workspace.
     */
    from: string;
    /**
     * An absolute path in the desktop.
     */
    to: string;
}

export interface Image {
    /**
     * A Debian or Ubuntu image: the desktop layer is installed with apt.
     */
    base?: string;
    /**
     * apt packages to install, e.g. [firefox-esr, mousepad].
     */
    packages?: string[];
}

export interface ProfileLimits {
    cpus?: number;
    /**
     * The longest a desktop may live, counted from its creation, while calls to it wait for a
     * person's approval: waiting pauses its ttl_seconds clock, never past this. See
     * design/details/resumable-approvals.md §4.
     */
    hold_seconds?: number;
    memory_mb?:    number;
    /**
     * The desktop's working time: it is destroyed this long after it was created, whatever the
     * agent does. Time spent waiting for a person to answer one of its calls doesn't count (see
     * hold_seconds).
     */
    ttl_seconds?: number;
}

/**
 * What happens to a desktop when a person rejects one of its calls, or nobody answers in
 * time. `keep`: it stays and the agent can try something else. `destroy`: it is destroyed
 * and the agent is told. `stop`: the whole run stops and its desktops are destroyed. A
 * change request always keeps it, for the retry. See design/details/resumable-approvals.md
 * §3.
 */
export type OnReject = "keep" | "destroy" | "stop";

export interface Screen {
    height?: number;
    width?:  number;
}

/**
 * A compose file the desktop comes up with by default: the desktop plus the services it
 * needs (desktop-stacks.md §2). Every service's networks are replaced by the profile's, and
 * the stack goes with the desktop. Not with network: host.
 */
export interface PurpleStack {
    /**
     * A compose file inside the workspace; its relative paths resolve inside its folder.
     */
    compose: string;
    /**
     * The service in the file that is the desktop. Its image and settings come from the
     * profile; the file may set only depends_on and environment for it.
     */
    desktop?: string;
}

export interface StackElement {
    /**
     * A compose file inside the workspace; its relative paths resolve inside its folder.
     */
    compose: string;
    /**
     * The service in the file that is the desktop. Its image and settings come from the
     * profile; the file may set only depends_on and environment for it.
     */
    desktop?: string;
}

/**
 * Workspace-wide eval settings (design/details/eval-capture.md).
 */
export interface Evals {
    /**
     * How recorded runs are captured as eval cases by `swarmkit eval-capture` and `POST
     * /evals/capture`.
     */
    capture?: Capture;
}

/**
 * How recorded runs are captured as eval cases by `swarmkit eval-capture` and `POST
 * /evals/capture`.
 */
export interface Capture {
    /**
     * Python regular expressions replaced with [REDACTED] in every captured case's input and
     * reference, before a capture is shown or written. A request's own patterns are added to
     * these, never replace them. Compiled when the workspace loads, so a pattern that does not
     * compile is a load error naming it. Inputs and outputs are stored as given, and the audit
     * redaction policy does not cover them, so this is what keeps an identifier out of an eval
     * set committed to git.
     */
    redact?: string[];
}

export interface EventElement {
    /**
     * Resolves to a bearer token sent with each POST, so the receiving application can tell a
     * real event from anything else that can reach its endpoint.
     */
    credentials_ref?: string;
    /**
     * webhook POSTs JSON; stdout prints it (development).
     */
    sink: Sink;
    /**
     * Event types to deliver. Omitted means all — which is the right default for a reconciling
     * consumer and the wrong one for a chatty webhook.
     */
    types?: string[];
    /**
     * Required for `webhook`.
     */
    url?: string;
}

/**
 * webhook POSTs JSON; stdout prints it (development).
 */
export type Sink = "webhook" | "stdout";

/**
 * How the runtime behaves when a gate is satisfied. See
 * design/details/extracting-the-channels.md.
 */
export interface Gates {
    /**
     * Continue the run as soon as its gate is resolved. On by default: otherwise every
     * application writes the same resume call, and the one that forgets leaves a run parked
     * after its gate is satisfied — a stall with no visible cause, because everything looks
     * resolved. Turn it off to batch or delay resumption; `POST /jobs/{id}/resume` still works
     * either way.
     */
    auto_resume?: boolean;
}

export interface Governance {
    config?: { [key: string]: any };
    /**
     * Mandatory decision skills that fire at specified trigger points. Topologies inherit these
     * and can override by id.
     */
    decision_skills?: DecisionSkillElement[];
    /**
     * Circuit breaker thresholds. Prevents runaway execution and cost overruns.
     */
    limits?: GovernanceLimits;
    /**
     * §21 open question — default yaml for v1.0.
     */
    policy_language?: PolicyLanguage;
    /**
     * GovernanceProvider implementation (design §8.5).
     */
    provider: GovernanceProvider;
}

/**
 * Binds a decision skill to a trigger point. Workspace bindings are inherited by all
 * topologies; topology bindings can override by id.
 */
export interface DecisionSkillElement {
    /**
     * Skill-specific configuration (confidence thresholds, retry limits, etc).
     */
    config?: { [key: string]: any };
    /**
     * Whether this binding is active. Set false in a topology to switch off a binding inherited
     * from the workspace. Separate from `required` because the two are different questions —
     * whether a skill runs, and whether its verdict can stop the run.
     */
    enabled?: boolean;
    /**
     * Decision skill ID. Must exist in workspace skill registry.
     */
    id: string;
    /**
     * Whether a failing verdict from this skill STOPS the run. true (the default) means a
     * `fail` rejects the output; false means the skill still runs and its rejection is advisory
     * — logged, not fatal. It does NOT disable the binding: use `enabled: false` for that.
     * Until 1.169.0 a falsey `required` silently discarded the binding, so an advisory skill
     * was never evaluated at all.
     */
    required?: boolean;
    /**
     * Comma-separated agent IDs this binding applies to. Default '*' = all agents in the
     * topology.
     */
    scope?: string;
    /**
     * When the skill fires: pre_input (before agent runs, validates user input), post_output
     * (after agent output), checkpoint (between task batches), pre_synthesis (before final
     * synthesis).
     */
    trigger: Trigger;
}

/**
 * When the skill fires: pre_input (before agent runs, validates user input), post_output
 * (after agent output), checkpoint (between task batches), pre_synthesis (before final
 * synthesis).
 */
export type Trigger = "pre_input" | "post_output" | "checkpoint" | "pre_synthesis";

/**
 * Circuit breaker thresholds. Prevents runaway execution and cost overruns.
 */
export interface GovernanceLimits {
    /**
     * Maximum estimated LLM cost (USD) per run before abort.
     */
    max_cost_per_run_usd?: number;
    /**
     * Maximum execution steps per individual agent before abort.
     */
    max_steps_per_agent?: number;
    /**
     * Maximum total steps across all agents in a single run. Default: 500.
     */
    max_steps_per_run?: number;
}

/**
 * §21 open question — default yaml for v1.0.
 */
export type PolicyLanguage = "yaml" | "rego" | "cedar";

/**
 * GovernanceProvider implementation (design §8.5).
 */
export type GovernanceProvider = "agt" | "mock" | "custom";

export interface SwarmKitWorkspaceIdentity {
    config?: { [key: string]: any };
    /**
     * Human-identity provider (design §16.1).
     */
    provider: IdentityProvider;
}

/**
 * Human-identity provider (design §16.1).
 */
export type IdentityProvider = "builtin" | "auth0" | "okta" | "google" | "azure-ad" | "oidc";

export type Kind = "Workspace";

/**
 * Knowledge bases agents can search and propose to (design/details/knowledge-bases.md).
 * Each base is an OKF bundle plus a rebuildable index, or an external store through an
 * adapter.
 */
export interface KnowledgeBases {
    bases?:    KnowledgeBase[];
    defaults?: Defaults;
}

export interface KnowledgeBase {
    /**
     * What the base holds. Agents read this to decide whether to search it.
     */
    description: string;
    /**
     * For `okf` bases: when the knowledge-builder topology runs.
     */
    enrich?: Enrichment;
    /**
     * This workspace's own agents always have access through grants; these open the base to
     * others.
     */
    expose?: Exposure;
    /**
     * Lowercase-kebab. Grants name it as `knowledge:<id>`.
     */
    id:      string;
    images?: Images;
    /**
     * `rag`: search documents. `okf`: curated knowledge (rag plus enrichment). `import`: an
     * existing OKF bundle. The rest connect an external store through an adapter and need
     * `server`.
     */
    kind:    BaseKind;
    layout?: Layout;
    /**
     * Where the OKF bundle lives in the workspace. Defaults to `knowledge/<id>`.
     */
    path?: string;
    /**
     * Regular expressions replaced with [REDACTED] on ingest.
     */
    redact?:  string[];
    refresh?: Refresh;
    /**
     * Flag text addressed to an AI before indexing. `auto`: web, crawl and connector sources.
     */
    screen?: ScreenSources;
    /**
     * For an adapter kind: the `mcp_servers` entry that provides the store.
     */
    server?:  string;
    sources?: KnowledgeSource[];
    /**
     * Defaults to `knowledge.defaults.writes`.
     */
    writes?: AgentWrites;
}

/**
 * For `okf` bases: when the knowledge-builder topology runs.
 */
export interface Enrichment {
    model?: string;
    /**
     * `build`: after every build. `manual`: only when asked. `off`: never. (Named `when`, not
     * `on`: YAML 1.1 reads a bare `on` key as `true`.)
     */
    when?: When;
}

/**
 * `build`: after every build. `manual`: only when asked. `off`: never. (Named `when`, not
 * `on`: YAML 1.1 reads a bare `on` key as `true`.)
 */
export type When = "build" | "manual" | "off";

/**
 * This workspace's own agents always have access through grants; these open the base to
 * others.
 */
export interface Exposure {
    a2a?:           boolean;
    llms_txt?:      boolean;
    mcp?:           boolean;
    openai_search?: boolean;
}

export interface Images {
    assets?: WhereImagesLive;
    /**
     * A vision model writes a description of each figure. Costs a model call per new image.
     */
    describe?: boolean;
    keep?:     boolean;
    model?:    string;
    ocr?:      boolean;
}

export type WhereImagesLive = "store" | "bundle";

/**
 * `rag`: search documents. `okf`: curated knowledge (rag plus enrichment). `import`: an
 * existing OKF bundle. The rest connect an external store through an adapter and need
 * `server`.
 */
export type BaseKind = "rag" | "okf" | "import" | "gbrain" | "graphiti" | "basic-memory" | "qdrant" | "memory" | "mcp";

export interface Layout {
    /**
     * `full` keeps converted text in the bundle; `outline` keeps only outlines, for very large
     * corpora.
     */
    materialize?: Materialize;
    /**
     * Pages per section for a PDF with no usable headings.
     */
    page_window?: number;
    /**
     * Large documents are split into section concepts of about this much text.
     */
    section_kb?: number;
}

/**
 * `full` keeps converted text in the bundle; `outline` keeps only outlines, for very large
 * corpora.
 */
export type Materialize = "full" | "outline";

export interface Refresh {
    /**
     * For example `6h`. Runs on serve's scheduler.
     */
    every?: string;
    /**
     * A source gone this long is deprecated, not deleted.
     */
    prune?: string;
}

/**
 * Flag text addressed to an AI before indexing. `auto`: web, crawl and connector sources.
 */
export type ScreenSources = "off" | "auto" | "all";

/**
 * Where a knowledge base's content comes from. One key per source.
 *
 * robots.txt is respected.
 */
export interface KnowledgeSource {
    /**
     * Globs to leave out.
     */
    exclude?: string[];
    /**
     * Workspace-relative glob, for example `docs/**\/*.md`. Reads are confined to the workspace.
     */
    path?: string;
    /**
     * A folder of files uploaded through serve or `swarmkit knowledge add`. Archives are
     * expanded, keeping their structure.
     */
    upload?: string;
    /**
     * One page, fetched and converted. A URL that points at an archive is expanded.
     */
    url?:     string;
    crawl?:   Crawl;
    sitemap?: string;
    git?:     GitRepository;
    /**
     * Passed to the skill.
     */
    args?: { [key: string]: any };
    /**
     * Any skill that returns documents, for example a Confluence or Google Drive export.
     */
    skill?: string;
}

export interface Crawl {
    /**
     * Off by default: private and loopback addresses are refused, against SSRF.
     */
    allow_private?: boolean;
    depth?:         number;
    exclude?:       string[];
    /**
     * Path patterns to follow, for example `/guides/*`.
     */
    include?:   string[];
    max_pages?: number;
    /**
     * Needs the browser extra.
     */
    render_js?: boolean;
    same_site?: boolean;
    url:        string;
}

export interface GitRepository {
    /**
     * A name from the workspace `credentials` block, for private repositories.
     */
    credential?: string;
    /**
     * Globs inside the repository. Defaults to Markdown, text and docs folders.
     */
    paths?: string[];
    /**
     * Defaults to the repository's default branch.
     */
    ref?: string;
    url:  string;
}

/**
 * Defaults to `knowledge.defaults.writes`.
 */
export type AgentWrites = "readonly" | "review" | "direct";

export interface Defaults {
    /**
     * Applied to every base, before a base's own patterns.
     */
    redact?: string[];
    /**
     * `auto`: hybrid when the `[knowledge]` extra is installed, keyword otherwise.
     */
    search?: Search;
    writes?: AgentWrites;
}

/**
 * `auto`: hybrid when the `[knowledge]` extra is installed, keyword otherwise.
 */
export type Search = "bm25" | "hybrid" | "auto";

export interface MCPServerElement {
    /**
     * Required when transport=stdio.
     */
    command?: string[];
    /**
     * A key_ref resolved through the workspace `credentials` block — 'credentials:<name>',
     * 'env:VAR' or 'file:/path'. For transport=http the resolved secret is sent as
     * `Authorization: Bearer <secret>`, which is what OAuth-protected remote MCP servers
     * expect. For stdio it is available to `env` values as {credential.<this-ref>}. Until
     * 1.204.0 this field was parsed and read by nothing, while `env`'s own description told
     * authors to use it for secrets — so a server configured exactly as documented connected
     * with no credentials at all.
     */
    credentials_ref?: string;
    /**
     * Working directory for stdio servers. Supports ${VAR} expansion. Defaults to workspace
     * root.
     */
    cwd?: string;
    /**
     * Whether each tool reads or writes, keyed by MCP tool name. Consulted by `permission:
     * readonly`, which allows a tool only when it is known to read. Declared here wins over the
     * server's own `readOnlyHint` annotation, because this is the half the operator controls; a
     * tool with neither is `unknown` and is denied under readonly rather than guessed at. Until
     * 1.199.0 write-ness was inferred by substring-scanning the tool name, which denied
     * `get_dataset` and `read_asset` on 'set' and let `truncate_table` and `purge_cache`
     * through.
     */
    effects?: { [key: string]: Effects };
    /**
     * Required when transport=http.
     */
    endpoint?: string;
    /**
     * Environment variables passed to a stdio server. Values support ${VAR} expansion from the
     * runtime process environment, and {credential.<ref>} which resolves through the workspace
     * `credentials` block (the same substitution command packs use). Prefer {credential.…} over
     * ${VAR} for secrets: it keeps the secret out of the runtime's own environment, so it
     * cannot leak into an unrelated subprocess.
     */
    env?: { [key: string]: string };
    /**
     * Extra HTTP headers for transport=http. Values support ${VAR} and {credential.<ref>}. For
     * a server whose scheme is not bearer — an API key in a custom header, say — set it here
     * instead of `credentials_ref`. An explicit Authorization header wins over the one derived
     * from `credentials_ref`.
     */
    headers?: { [key: string]: string };
    id:       string;
    /**
     * Governance permission tier for this server's tools. open: skip governance checks.
     * cautious (default): reads auto-approved, writes go through governance. strict: all calls
     * require explicit approval. readonly: write operations denied.
     */
    permission?: Permission;
    /**
     * Per-tool permission overrides. Keys are MCP tool names, values are permission tiers that
     * override the server default.
     */
    permission_overrides?: { [key: string]: Permission };
    /**
     * Values a run may put in this server's `endpoint`, as `{run.context.<key>}`
     * (design/details/dots-files.md §5). Key: the run-context key; value: a regular expression
     * the run's value must match in full. A run's context comes from its caller: an AG-UI run's
     * `context` entries, or `context.<key>` labels. The value only narrows what the server's
     * credential already allows, so use it to scope a server to one tenant's data
     * (`http://kb:8765/mcp/{run.context.kb}` with `kb: "^dots-[0-9a-f]{16}$"`), never to widen
     * access. A run without a matching value doesn't connect to the server, and its tools say
     * why. transport=http only; `{run.context.…}` is read in `endpoint` and nowhere else.
     */
    run_context?: { [key: string]: string };
    /**
     * Docker image for sandboxed servers. Defaults to swarmkit-mcp-sandbox (Python + mcp SDK).
     * Use node:22-slim for Node.js servers.
     */
    sandbox_image?: string;
    /**
     * True forces Docker-or-equivalent isolation (design §8.8).
     */
    sandboxed?: boolean;
    transport:  Transport;
}

export type Transport = "stdio" | "http";

/**
 * Workspace memory (design/details/memory-by-default.md). Absent means enabled with
 * defaults: memory-reader runs before every agent and memory-writer after, and the
 * governed-memory / memory-reconcile skills are bundled so curated memory exists. A
 * memory-reader or memory-writer bound explicitly under governance.decision_skills is used
 * as written. enabled: false switches off everything automatic (no auto-bindings, no
 * bundled skills); what the workspace wires explicitly still works, and an explicit
 * memory-reader/-writer binding next to enabled: false is a resolution error.
 */
export interface Memory {
    /**
     * Whether memory is on by default. false: no automatic reader/writer bindings and no
     * bundled memory skills.
     */
    enabled?: boolean;
    /**
     * Config for the auto-bound memory-reader (ignored when memory-reader is bound explicitly).
     */
    reader?: Reader;
    /**
     * Config for the auto-bound memory-writer (ignored when memory-writer is bound explicitly).
     * One model call per run whose output clears min_output_length.
     */
    writer?: Writer;
}

/**
 * Config for the auto-bound memory-reader (ignored when memory-reader is bound explicitly).
 */
export interface Reader {
    max_results?:          number;
    search_scope?:         SearchScope;
    similarity_threshold?: number;
}

export type SearchScope = "user" | "all" | "both";

/**
 * Config for the auto-bound memory-writer (ignored when memory-writer is bound explicitly).
 * One model call per run whose output clears min_output_length.
 */
export interface Writer {
    min_output_length?: number;
}

export interface Metadata {
    /**
     * Arbitrary key-value metadata the runtime ignores. For enterprise use: cost_center, team,
     * environment, compliance tags, etc.
     */
    annotations?: { [key: string]: string };
    description?: string;
    id:           string;
    name:         string;
}

export interface ModelProviderElement {
    /**
     * Fully-qualified Python class path.
     */
    class:       string;
    config?:     { [key: string]: any };
    provider_id: string;
}

export interface Organisation {
    id:    string;
    name?: string;
}

/**
 * Default planning behavior for all topologies in this workspace. Topology-level planning
 * overrides these defaults.
 */
export interface Planning {
    /**
     * Leaders must call create-scope before synthesis.
     */
    scope_required?: boolean;
    /**
     * Default synthesis/output roles for all topologies: auto-wired to depend on research tasks
     * so they run last. Defaults to ['self', 'document-writer']. Topology-level planning
     * overrides this.
     */
    synthesis_roles?: string[];
    /**
     * Default role name for the automatic synthesis step. Defaults to 'synthesizer'.
     * Topology-level planning overrides this.
     */
    synthesizer_role?: string;
    /**
     * Enforce two-phase planning for all topologies.
     */
    two_phase?: boolean;
}

/**
 * Configuration for swarmkit serve mode. Controls job concurrency, timeouts, MCP server
 * lifecycle, and canary deployments.
 */
export interface Server {
    /**
     * A2A (Agent2Agent) server. When enabled, `swarmkit serve` publishes an Agent Card at
     * /.well-known/agent-card.json with one skill per topology and answers the A2A task API at
     * /a2a — a transport onto the same jobs, gates and audit as POST /run. See
     * design/details/a2a-interop.md.
     */
    a2a?:  A2A;
    auth?: Auth;
    /**
     * Canary deployment configuration. Routes traffic between topology versions by weight with
     * optional auto-promotion. See design/details/canary-deployments.md.
     */
    canary?: Canary;
    jobs?:   Jobs;
    /**
     * Upload and archive limits for knowledge bases, shown to users before they upload.
     */
    knowledge?: KnowledgeUploads;
    mcp?:       MCP;
    /**
     * The address people reach this server at, as scheme and host (no path):
     * `https://swarmkit.example.com`. Used to build the OAuth sign-in's redirect URI when serve
     * sits behind a proxy or an app that forwards the callback
     * (design/details/connect-in-chat.md). Wins over forwarded headers.
     */
    public_url?: string;
    /**
     * Addresses or CIDR ranges of proxies whose `X-Forwarded-Host` and `X-Forwarded-Proto`
     * serve believes when it builds the OAuth redirect URI. Empty by default: forwarded headers
     * from anyone else are ignored, so a spoofed header can't send a sign-in's authorization
     * code to another host.
     */
    trusted_proxies?: string[];
}

/**
 * A2A (Agent2Agent) server. When enabled, `swarmkit serve` publishes an Agent Card at
 * /.well-known/agent-card.json with one skill per topology and answers the A2A task API at
 * /a2a — a transport onto the same jobs, gates and audit as POST /run. See
 * design/details/a2a-interop.md.
 */
export interface A2A {
    /**
     * Whether to publish the Agent Card and serve the A2A task API.
     */
    enabled?: boolean;
    /**
     * What the Agent Card says about this instance. Defaults come from the workspace name.
     */
    identity?: A2AIdentity;
}

/**
 * What the Agent Card says about this instance. Defaults come from the workspace name.
 */
export interface A2AIdentity {
    /**
     * One paragraph on what this instance does, shown to discovering agents.
     */
    description?: string;
    /**
     * Human-readable agent name on the card (default: the workspace name).
     */
    name?: string;
    /**
     * Provider organization on the card.
     */
    organization?: string;
    /**
     * Public base URL other agents should call (default: derived from the request that fetched
     * the card). Set it behind a proxy.
     */
    url?: string;
}

/**
 * HTTP authentication for swarmkit serve. Off by default (provider: none). For a
 * non-loopback bind, leaving provider=none refuses to start unless require_on_nonloopback
 * is false (default-secure). See design/details/control-plane/12-auth.md.
 */
export interface Auth {
    config?: Config;
    /**
     * none: open access (default; only safe on loopback). api_key: bearer tokens from a static
     * key registry. jwt: OIDC-compliant JWT bearer tokens (RS256/ES256 + JWKS).
     */
    provider?: AuthProvider;
    /**
     * When true (default), a non-loopback bind (--host other than 127.0.0.1/::1) with
     * provider=none refuses to start. Set false to allow an open non-loopback bind (not
     * recommended).
     */
    require_on_nonloopback?: boolean;
}

/**
 * Provider-specific auth config. keys[] for api_key;
 * issuer/audience/jwks_url/scopes_claim/client_id/scope for jwt; identity/identity_name for
 * none.
 */
export interface Config {
    /**
     * Expected token audience (provider: jwt). Default: swarmkit.
     */
    audience?: string;
    /**
     * The browser's OIDC client registration (provider: jwt), advertised to clients via
     * /auth-info. The server never uses it to validate anything — it advertises it because the
     * portal ships as a pre-built static export, so a build-time env var would be fixed at
     * publish and the same wheel serves every deployment. Without it the portal cannot start a
     * sign-in flow.
     */
    client_id?: string;
    /**
     * Who the caller is asserted to be (provider: none). Default: anonymous. This mode already
     * grants wildcard scopes and authorizes everything, so naming the operator confers no new
     * capability — but the approval engine matches this value against members: in
     * swarm/roles.yaml, so it is what makes a local gate approvable without standing up an
     * identity provider. Asserted, not authenticated: the audit records provider=none.
     */
    identity?: string;
    /**
     * Display name for that identity (provider: none). Defaults to the identity itself.
     */
    identity_name?: string;
    /**
     * OIDC issuer URL (provider: jwt).
     */
    issuer?: string;
    /**
     * JWKS URL (provider: jwt). Defaults to {issuer}/.well-known/jwks.json.
     */
    jwks_url?: string;
    /**
     * API key registry (provider: api_key).
     */
    keys?: KeyElement[];
    /**
     * OIDC scopes the portal requests (provider: jwt), advertised via /auth-info. Default:
     * openid profile email.
     */
    scope?: string;
    /**
     * JWT claim holding scopes (provider: jwt). Default: scope.
     */
    scopes_claim?: string;
}

/**
 * One API key. Grant scopes via a tier (read/run/admin → serve:* scopes) OR explicit scopes
 * — not both.
 */
export interface KeyElement {
    /**
     * Stable id for this caller (appears in audit).
     */
    client_id: string;
    /**
     * Human-readable name. Defaults to client_id.
     */
    client_name?: string;
    /**
     * Reference to the secret, never a literal: 'env:VAR' or a credentials entry. Resolved at
     * startup.
     */
    key_ref: string;
    /**
     * Explicit scopes, as an alternative to tier (e.g. ['serve:read','serve:run']).
     */
    scopes?: string[];
    /**
     * Transport scope tier: read (observe) | run (+ execute) | admin (+ mutate
     * artifacts/rollout). Expands to serve:* scopes.
     */
    tier?: Tier;
}

/**
 * Transport scope tier: read (observe) | run (+ execute) | admin (+ mutate
 * artifacts/rollout). Expands to serve:* scopes.
 */
export type Tier = "read" | "run" | "admin";

/**
 * none: open access (default; only safe on loopback). api_key: bearer tokens from a static
 * key registry. jwt: OIDC-compliant JWT bearer tokens (RS256/ES256 + JWKS).
 */
export type AuthProvider = "none" | "api_key" | "jwt";

/**
 * Canary deployment configuration. Routes traffic between topology versions by weight with
 * optional auto-promotion. See design/details/canary-deployments.md.
 */
export interface Canary {
    /**
     * Canary routes. Each route splits traffic for one topology across multiple versions.
     */
    routes?: RouteElement[];
}

/**
 * Traffic splitting rule for a single topology.
 */
export interface RouteElement {
    /**
     * Topology name (matches metadata.name). Must exist in the workspace.
     */
    topology: string;
    /**
     * Version entries. Weights must sum to 100.
     */
    versions: VersionElement[];
}

/**
 * A single version in a canary route with its traffic weight and optional promotion
 * criteria.
 */
export interface VersionElement {
    /**
     * Auto-promotion criteria. When all conditions are met, this version is promoted to 100%
     * traffic.
     */
    promote_when?: PromoteWhen;
    /**
     * Topology version (semver). Must match a topology file's metadata.version.
     */
    version: string;
    /**
     * Percentage of traffic routed to this version (0-100).
     */
    weight: number;
}

/**
 * Auto-promotion criteria. When all conditions are met, this version is promoted to 100%
 * traffic.
 *
 * Conditions that must ALL be met for auto-promotion of a canary version.
 */
export interface PromoteWhen {
    /**
     * Maximum average drift score. E.g. 0.30 = low drift tolerance.
     */
    drift_below?: number;
    /**
     * Maximum error rate (failed/total). E.g. 0.05 = 5% error rate threshold.
     */
    error_rate_below?: number;
    /**
     * Minimum number of completed runs before promotion is eligible.
     */
    min_runs?: number;
    /**
     * Evaluation window in minutes. Only runs within this window count toward promotion
     * criteria.
     */
    window_minutes?: number;
}

export interface Jobs {
    /**
     * Maximum number of concurrent topology executions.
     */
    max_concurrent?: number;
    /**
     * Per-job execution timeout in seconds.
     */
    timeout_seconds?: number;
}

/**
 * Upload and archive limits for knowledge bases, shown to users before they upload.
 */
export interface KnowledgeUploads {
    allowed?: string[];
    /**
     * When set, git sources must use one of these hosts.
     */
    allowed_git_hosts?: string[];
    /**
     * Decompression-bomb caps, enforced while extracting.
     */
    archives?:       ArchiveLimits;
    max_file_mb?:    number;
    max_request_mb?: number;
}

/**
 * Decompression-bomb caps, enforced while extracting.
 */
export interface ArchiveLimits {
    max_members?:         number;
    max_nesting?:         number;
    max_ratio?:           number;
    max_uncompressed_gb?: number;
}

export interface MCP {
    /**
     * Whether to start MCP servers at boot in serve mode.
     */
    enabled?: boolean;
}

export interface Storage {
    /**
     * Where pipeline stage outputs live. Defaults to `database` on the storage.runtime engine.
     * Read by the runtime since the bundled orchestrator shipped, but undeclarable until
     * 1.130.0 — `additionalProperties: false` rejected the very key the code looked for.
     */
    artifacts?: Artifacts;
    /**
     * Append-only audit trail. Inherits storage.runtime unless it overrides it.
     */
    audit?: Audit;
    /**
     * LangGraph run-state checkpointer. The one block that does NOT inherit storage.runtime:
     * postgres here needs `pip install 'swarmkit-runtime[postgres]'`, so it is opt-in rather
     * than implied.
     */
    checkpoints?:     Checkpoints;
    knowledge_bases?: KnowledgeBasesClass;
    /**
     * Backend for jobs, conversations, usage, pipeline sagas, artifacts, fleet enrollment and
     * governed memory. Every other storage block inherits this one unless it overrides it.
     * Defaults to sqlite at .swarmkit/store.sqlite.
     */
    runtime?: Runtime;
}

/**
 * Where pipeline stage outputs live. Defaults to `database` on the storage.runtime engine.
 * Read by the runtime since the bundled orchestrator shipped, but undeclarable until
 * 1.130.0 — `additionalProperties: false` rejected the very key the code looked for.
 */
export interface Artifacts {
    backend?: ArtifactsBackend;
    /**
     * s3 backend: bucket name (requires the boto3 optional dep).
     */
    bucket?: string;
    /**
     * database backend: override the inherited connection URL.
     */
    database_url?: string;
    /**
     * filesystem backend: root directory. Defaults to .swarmkit/artifacts.
     */
    path?: string;
    /**
     * s3 backend: key prefix.
     */
    prefix?: string;
}

export type ArtifactsBackend = "database" | "filesystem" | "s3";

/**
 * Append-only audit trail. Inherits storage.runtime unless it overrides it.
 */
export interface Audit {
    /**
     * Audit backend. Defaults to whatever storage.runtime resolves to. ('agt' was accepted here
     * until 1.130.0, but no writer ever implemented it — selecting it silently wrote sqlite.)
     */
    backend?:        DefaultBackendEnum;
    retention_days?: number;
    /**
     * Connection URL for the postgres backend. Supports ${ENV_VAR} and ${ENV_VAR:-default}
     * interpolation. Optional: inherits storage.runtime.url when omitted.
     */
    url?: string;
}

/**
 * Audit backend. Defaults to whatever storage.runtime resolves to. ('agt' was accepted here
 * until 1.130.0, but no writer ever implemented it — selecting it silently wrote sqlite.)
 *
 * Checkpointer backend. Defaults to sqlite at .swarmkit/state/checkpoints.db.
 *
 * Storage backend. sqlite (default, zero config) or postgres (production, shared).
 */
export type DefaultBackendEnum = "sqlite" | "postgres";

/**
 * LangGraph run-state checkpointer. The one block that does NOT inherit storage.runtime:
 * postgres here needs `pip install 'swarmkit-runtime[postgres]'`, so it is opt-in rather
 * than implied.
 */
export interface Checkpoints {
    /**
     * Checkpointer backend. Defaults to sqlite at .swarmkit/state/checkpoints.db.
     */
    backend?: DefaultBackendEnum;
    path?:    string;
    /**
     * Connection URL for the postgres backend. Supports ${ENV_VAR} and ${ENV_VAR:-default}
     * interpolation. Optional: inherits storage.runtime.url when omitted.
     */
    url?: string;
}

export interface KnowledgeBasesClass {
    default_backend?: DefaultBackendEnum;
}

/**
 * Backend for jobs, conversations, usage, pipeline sagas, artifacts, fleet enrollment and
 * governed memory. Every other storage block inherits this one unless it overrides it.
 * Defaults to sqlite at .swarmkit/store.sqlite.
 */
export interface Runtime {
    /**
     * Storage backend. sqlite (default, zero config) or postgres (production, shared).
     */
    backend?: DefaultBackendEnum;
    /**
     * Connection URL for the postgres backend. Supports ${ENV_VAR} and ${ENV_VAR:-default}
     * interpolation. May also be supplied as SWARMKIT_STORE_URL or DATABASE_URL, which take
     * precedence over this file.
     */
    url?: string;
}

/**
 * Automatic synthesis config. When set, the compiler invokes a large-context model directly
 * with all research results instead of having the architect write the document.
 */
export interface Synthesis {
    /**
     * Model name for synthesis (e.g. gemini-2.5-flash).
     */
    model: string;
    /**
     * Custom system prompt for the synthesizer. Overrides the platform default. Use this to
     * control document style, diagram generation (mermaid), grounding rules, and section
     * handling.
     */
    prompt?: string;
    /**
     * Model provider ID (e.g. google, openrouter, anthropic).
     */
    provider: string;
}

