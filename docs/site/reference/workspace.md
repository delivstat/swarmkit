# Workspace

A **workspace** is the top-level SwarmKit artifact (`kind: Workspace`, in `workspace.yaml`) that carries deployment-level configuration: identity, governance, model providers, credentials, the MCP server registry, storage backends, and serve-mode settings. Topologies, skills, archetypes, funnels, triggers, and the rest live *in* a workspace and inherit its configuration.

See the [workspace schema design note](https://github.com/delivstat/swarmkit/blob/main/design/details/workspace-schema-v1.md). This page is the artifact reference.

## Fields

Only `apiVersion`, `kind`, and `metadata` (`id` + `name`) are required; everything else is optional.

| Field | What it does |
|---|---|
| `metadata` | `id`, `name`, optional `description`, and free-form `annotations`. |
| `organisation` / `team` | Optional org/team identity (`{ id, name? }`). |
| `governance` | `provider` (`agt`/`mock`/`custom`), `policy_language` (`yaml`/`rego`/`cedar`), `limits` (circuit breakers: `max_steps_per_agent`, `max_steps_per_run`, `max_cost_per_run_usd`), and `decision_skills[]` inherited by all topologies. |
| `memory` | Memory on by default: `enabled` (default `true`), `reader` (`max_results`, `similarity_threshold`, `search_scope`) and `writer` (`min_output_length`) for the automatically bound `memory-reader` / `memory-writer`; the `governed-memory` and `memory-reconcile` skills are bundled unless the workspace defines its own. `enabled: false` switches everything automatic off — [Workspace memory](workspace-memory.md). |
| `identity` | Human-identity provider (`builtin`/`auth0`/`okta`/`google`/`azure-ad`/`oidc`). |
| `model_providers` | Python-class registrations (`class`, `provider_id`, `config`) for a custom `ModelProvider`. The usual way to add a provider is a YAML file in `<workspace>/providers/` — see [Model provider](model-provider.md). |
| `credentials` | Named credential **references** (never literals): each `{ source, config }` where `source` is `env`, `file`, `oauth` (a token obtained by logging in from the portal, stored encrypted per owner and refreshed before a run — see [Connections](connections.md)) or `stored` (a key or app password a person enters once, from a chat's card or `PUT /api/connect/{credential}/secret`, kept encrypted per owner; `config.hint` says where to find it). `identity` (`global` or `per-user`) says whose it is; `label` and `category` (one kind or a list) mark an account a person connects for themselves, which `swarmkit connections-server` lists for agents ([Which accounts an agent can offer](connections.md#which-accounts-an-agent-can-offer)). The cloud sources (`hashicorp-vault`, `aws-secrets-manager`, `gcp-secret-manager`, `azure-key-vault`, `plugin`) are accepted by the schema and refused at resolution until a `SecretsProvider` is wired for them. |
| `mcp_servers` | The MCP registry: `id`, `transport` (`stdio`+`command` or `http`+`endpoint`), `env`, `credentials_ref`, `sandboxed`/`sandbox_image`, governance `permission` tiers (`open`/`cautious`/`strict`/`readonly`), and `run_context` (`{key: pattern}`: an `http` endpoint may read `{run.context.<key>}`, so each run connects to its own URL — see [Servers scoped to the run](#servers-scoped-to-the-run)). |
| `connections` | `addable`: skill-catalogue bundle ids a person may add from the chat; each bundle carries its server, skills and the credential it needs (see [Adding a provider from the chat](connections.md#adding-a-provider-from-the-chat)). `desktop`: a desktop profile id offered when nothing else fits, for a site with only a web page (see [A site with no connection](connections.md#a-site-with-no-connection-a-desktop)). |
| `storage` | Backends for `checkpoints`, `audit`, `runtime` (jobs/conversations/usage), `artifacts`, `memory`, `fleet` and `knowledge_bases` (`default_backend: sqlite \| postgres`) — each `sqlite` or `postgres`, following `storage.runtime` unless they declare their own block ([Storage](storage.md)). `storage.artifacts` additionally takes `database_url` (override the inherited connection URL) or, for the `s3` backend, `bucket` (needs the `boto3` optional dependency). |
| `context_compression` | Opt-in read-side compression of bulk tool output: `backend` (`off` default / `columnar` / `headtail` / `plugin`, the last with `backend_class`), `min_bytes` (below which nothing is compressed), and `overrides[]` per surface — each with `match` (tool name glob) or `match_server` (glob on the backing MCP server id, e.g. `logs-*`) and its own `backend` / `min_bytes`. |
| `planning` / `synthesis` | Workspace-default planning and synthesis config, overridable per topology. |
| `events` | Where the runtime pushes what happened: `[{ sink: webhook \| stdout, url, credentials_ref, types }]`. Best-effort; `GET /events?after=<cursor>` is the durable log — see [Events](events.md). |
| `approvals` | What a `strict` call does while it waits for a person: `inline_wait_seconds` (default 60, `0` parks at once) and `park` (default `true`). See [Approvals that wait](#approvals-that-wait). |
| `gates` | `auto_resume` (default `true`): a run continues as soon as its gate is resolved, so an application does not have to call `POST /jobs/{id}/resume` — turn it off to batch or delay. |
| `desktops` | Disposable desktops agents create, operate and destroy through `swarmkit desktop-server`: `max_concurrent`, and `profiles[]` with `id`, `description`, `image` (`base`, apt `packages`), `start` (argv list), `screen`, `limits` (`cpus`, `memory_mb`, `ttl_seconds`, `hold_seconds`: waiting for a person pauses the ttl clock, never past this), `on_reject` (`keep` \| `destroy` \| `stop`: what a rejected or expired call does to the desktop), `approve` (actions that wait for a person on this profile: `create`, `click`, `type`, `key`, `scroll`, `destroy`), `network` (`deny` \| `allowlist` + `allow` \| `host`: the host's network and VPN, no isolation from it; creating one needs approval by default), `files` (copied in from the workspace), `stack` (`compose`, `desktop`: a compose file brought up with the desktop) and `stacks` (others a `desktop_create` call may name) and `agent_stacks` (`images`, `build`: lets agents propose stacks, which always wait for a person). See [Disposable desktops](../guides/disposable-desktops.md). |
| `command_packs` | Local binaries exposed as `command` skills — the sibling of `mcp_servers` for capabilities that already exist as executables (`design/details/command-packs.md`). |
| `server` | `swarmkit serve` config: `jobs` (`max_concurrent`, `timeout_seconds`), `mcp.enabled`, `a2a` (`enabled`, `identity`), `canary` routes, and `auth`. |

### Approvals that wait

A call to a `strict` MCP server, command pack or agent skill goes to the review inbox and waits for
a person (design: `design/details/resumable-approvals.md`).

```yaml
approvals:
  inline_wait_seconds: 60   # wait in place this long; 0 parks at once (unattended runs)
  park: true                # then park the run; false denies instead, as before 1.276.0
```

- **Answered within the inline wait:** the call runs, or doesn't, and the run carries on.
- **Started from a chat (AG-UI):** the run parks at once whenever it can park, whatever
  `inline_wait_seconds` says. Its person answers on the chat's card, and the chat is only sent that
  card once the run parks, so waiting in place would leave them looking at nothing.
- **Not answered:** the run **parks**. The job shows `deferred`, and the CLI prints the review id
  and the commands to answer it. Nothing is lost: the agent's turn is saved under
  `.swarmkit/parked/<run>/<agent>.json`, next to the inbox.
- **Answered later:** under `swarmkit serve` the run resumes by itself (unless
  `gates.auto_resume: false`). From the CLI, answer, then `swarmkit run <ws> <topology> --resume`.
  The resume starts at that call: the model isn't asked again for the turn that parked, and calls
  in that turn that already ran don't run twice. Policy is checked again; the person isn't.

What the agent is told, in the runtime's own words:

| Answer | The call | The agent sees |
|---|---|---|
| `swarmkit review approve <id> [-m …]` | runs | the result, plus the reviewer's comment if there is one, to follow |
| `swarmkit review reject <id> -m …` | doesn't run | the reason, and not to repeat the call as it was |
| `swarmkit review request-changes <id> -m …` | doesn't run | what to change; a new call is reviewed again. The comment is required |
| nobody, or the item is gone | doesn't run | that the request expired |

In the portal, **Gates** shows each waiting call with what would run, and the same three answers.

**Who answered** is recorded on the item and in the `approval_response` audit event, and the agent
is told by name ("Reviewer alice@example.com approved this call…"). Over HTTP and in the portal it
is the signed-in identity (a fleet's signed assertion of the person, if it sends one; `anonymous`
under `auth.provider: none` unless `identity` is set). From the CLI it is `cli:<os user>`. It is
never taken from the request body.
**Request changes** stays disabled until the comment says what to change:

![A strict call waiting on the Gates page, with its arguments and Approve, Request changes and Reject](img/portal-gates-tool-call-comment.png)

A run that can't park (no checkpointer, or a call from an MCP front door or the harness gateway,
where there's no agent turn to save) waits inline and is then denied.

### Servers scoped to the run

An `http` server's `endpoint` may read a value from the run's context, so each run connects to its
own URL. dots gives each chat its own simple-kb base this way:

```yaml
mcp_servers:
  - id: chat-files
    transport: http
    endpoint: http://skb:8765/mcp/{run.context.kb}
    credentials_ref: skb-dots
    run_context:
      kb: "^dots-[0-9a-f]{16}$"     # the pattern the run's value must match, in full
```

- **Where the value comes from:** the run's label `context.<key>`. An AG-UI run's `context`
  entries become these labels (lowercase keys, string values up to 256 characters), and
  `POST /run` takes them as `labels`.
- **Only declared keys, only matching values.** A value that doesn't match its pattern in full,
  or a run without one, can't connect; the server's tools say why. `dots-3f9a/../admin` never
  rides in on a pattern meant for one id.
- **One session per resolved URL,** so two runs with different values never share a connection.
  Idle sessions close on the usual idle timeout.
- **`http` only, and only `endpoint`.** A command, header or environment value built from a run's
  input would be a way in rather than a way to narrow; the workspace refuses to load one.
- **The credential still decides what's allowed.** The value only picks among what the server's
  token may already reach.

### Serve authentication (`server.auth`)

`provider`: `none` (default; only safe on loopback) \| `api_key` \| `jwt`. A non-loopback bind with `provider: none` **refuses to start** unless `require_on_nonloopback: false` (default-secure). `api_key` needs `config.keys[]` (each `{ key_ref, client_id, client_name?, tier | scopes }` — `client_name` is the human-readable name shown in audit and `/whoami`, defaulting to the id); `jwt` needs `config.issuer` and reads scopes from the `scopes_claim` claim (default `scope`); `none` may set `identity` / `identity_name` so a loopback deployment still records who acted.

### Canary (`server.canary.routes`)

Each route splits one topology's traffic across ≥2 `versions` whose `weight` sums to 100, with optional `promote_when` criteria (`min_runs`, `error_rate_below`, `drift_below`, `window_minutes`).

## Schema shape

```yaml
apiVersion: swarmkit/v1
kind: Workspace
metadata:
  id: my-swarm                   # required
  name: My Swarm                 # required
governance:
  provider: agt
  limits:
    max_steps_per_run: 500
    max_cost_per_run_usd: 25
model_providers:
  - class: swarmkit_runtime.model_providers.openrouter.OpenRouterProvider
    provider_id: openrouter
credentials:
  github:
    source: env
    config: { var: GITHUB_TOKEN }
mcp_servers:
  - id: github
    transport: stdio
    command: ["npx", "-y", "@modelcontextprotocol/server-github"]
    credentials_ref: github
    permission: cautious
storage:
  checkpoints: { backend: sqlite, path: .swarmkit/checkpoints.sqlite }
server:
  jobs: { max_concurrent: 5, timeout_seconds: 300 }
  auth:
    provider: api_key
    config:
      keys:
        - key_ref: env:SWARMKIT_API_KEY
          client_id: ci
          tier: run
```

## Authoring a workspace

`get_schema("workspace")` returns the full shape. Credentials are always references, never literal secrets. For the dev/staging/prod split and `${VAR}` interpolation, see [Environment configuration](env-config.md); for the memory subsystem, see [Workspace memory](workspace-memory.md).

## See also

- [Environment configuration](env-config.md) — `${property.path}` / `${VAR}` resolution across `workspace.yaml` and every artifact.
- [Workspace memory](workspace-memory.md) · [Serve mode](serve.md) · [Telemetry configuration](telemetry.md).
