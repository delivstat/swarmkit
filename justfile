# SwarmKit task runner. Run `just` with no args to list commands.

set shell := ["bash", "-uc"]
set dotenv-load := true

default:
    @just --list

# ---- Install ----

install: install-py install-js
    @echo "All dependencies installed."

install-py:
    uv sync --all-packages

install-js:
    pnpm install

# ---- Lint / format / typecheck ----

lint: lint-py lint-js

lint-py:
    uv run ruff check .

lint-js:
    pnpm run lint

format:
    uv run ruff format .
    pnpm run format

typecheck: typecheck-py typecheck-js

typecheck-py:
    uv run mypy packages/runtime packages/schema/python

typecheck-js:
    pnpm run typecheck

# ---- Test ----

test: test-py test-js

test-py:
    uv run pytest

# Serial run, for when a parallel failure might be order-dependent.
test-py-serial:
    uv run pytest -p no:xdist

test-js:
    pnpm run test

# Control-plane OIDC-login browser e2e (Playwright). Not in CI — run locally. Extra args pass
# through to `playwright test`, e.g. `just e2e --headed`.
e2e *args:
    @scripts/e2e.sh {{args}}

# ---- Build ----

build: build-py build-js

build-py:
    uv build --all-packages

# Regenerate every CI-checked docs artifact in one shot. Adding an HTTP route silently breaks
# both `docs/site/reference/http-api.md` (via scripts/gen_reference.py) and `llms-full.txt` +
# `docs/site/llms-full.txt` (via scripts/build_llms_full.py); forgetting either turns CI red.
# Run this after any change that affects routes, CLI commands, or published reference pages.
regen-docs:
    uv run python scripts/gen_reference.py
    uv run python scripts/build_llms_full.py
    cp llms.txt docs/site/llms.txt
    @echo "regenerated: docs/site/reference/*.md, llms-full.txt, docs/site/llms-full.txt, docs/site/llms.txt"

build-js:
    pnpm run build

# Build the web portal static export and stage it into the swarmkit-webui package (serve-hosted-webui.md).
# `swarmkit serve` then hosts it when swarmkit-runtime[ui] is installed. Assets are generated, not committed.
build-webui:
    pnpm --filter @swarmkit/ui build
    rm -rf packages/webui/src/swarmkit_webui/_static
    cp -r packages/ui/out packages/webui/src/swarmkit_webui/_static
    touch packages/webui/src/swarmkit_webui/_static/.gitkeep
    @echo "staged portal → packages/webui/src/swarmkit_webui/_static ($(find packages/webui/src/swarmkit_webui/_static -type f | wc -l) files)"

# ---- Runtime helpers ----


# Internal: run the cross-language schema demo for one artifact type.
_demo-schema artifact:
    @echo "── Python (swarmkit-schema) ──"
    @uv run python scripts/demo_schema.py {{artifact}}
    @echo ""
    @echo "── TypeScript (@swarmkit/schema) ──"
    @pnpm --silent --filter @swarmkit/schema exec node scripts/demo-schema.mjs {{artifact}}

# Per-artifact demos (valid + invalid fixtures in both Python and TS).
# Demo: `think` set on an agent reaches Ollama at the payload root, where it is read.
demo-ollama-think:
    uv run python packages/runtime/demos/ollama_think_option.py

# Demo: a model provider is a YAML file — add one, inherit from it, and watch the ceiling refuse.
demo-providers:
    uv run python packages/runtime/demos/declarative_providers.py

# Demo: a strict MCP server's calls wait in the review inbox: one approved, one rejected (#1157).
demo-strict-approval:
    uv run python packages/runtime/demos/strict_tier_approval.py

# A run parks on a person's approval and resumes at the same call (#1165).
demo-resumable-approvals:
    uv run python packages/runtime/demos/resumable_approvals.py

# A desktop waits for a person without using up its time, and outlives its server (#1165). Docker.
demo-desktop-hold:
    uv run python packages/runtime/demos/desktop_hold.py

# A skill pins its tool's arguments: the model can't change them and isn't asked for them (#1183).
demo-pinned-arguments:
    uv run python packages/runtime/demos/pinned_arguments.py

# A network: host desktop reaches a host-only service that a deny desktop can't (#1183). Docker.
demo-desktop-host-network:
    uv run python packages/runtime/demos/desktop_host_network.py

# A network: internet desktop loads a public site; LAN, metadata and odd ports are refused (#1271). Docker.
demo-desktop-internet:
    uv run python packages/runtime/demos/desktop_internet.py

# An agent designs a desktop; its first use waits for the person; packages are audited (#1271). Docker.
demo-desktop-agent-profile:
    uv run python packages/runtime/demos/desktop_agent_profile.py

# Two people over real serve: a design private until shared, kept for bob when alice leaves (#1271).
demo-desktop-profile-sharing:
    uv run python packages/runtime/demos/desktop_profile_sharing.py

# The dots Operator Dot designs a desktop and you approve it in the chat (needs Docker; then run
# `SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev` in reference/apps/dots). agent-designed-desktops.md §4.
demo-dots-designed-desktop port="8199":
    uv run python packages/runtime/demos/dots_designed_desktop_serve.py --port {{port}}

# A desktop that comes up with an operator-written compose stack (#1183). Docker.
demo-desktop-stack:
    uv run python packages/runtime/demos/desktop_stack.py

# An agent proposes a stack, a person approves it with the CLI, the desktop runs exactly it (#1183).
demo-desktop-agent-stack:
    uv run python packages/runtime/demos/desktop_agent_stack.py

# Record the disposable-desktops guide's video into docs/site/img/desktops (#1165). Docker.
demo-desktop-video:
    uv run python packages/runtime/demos/desktop_video.py

# Record the desktop-stacks guide's video: an agent's stack, approved, used in Firefox (#1183). Docker.
demo-desktop-stack-video:
    uv run python packages/runtime/demos/desktop_stack_video.py

# examples/desktop-order-desk, recorded with scripted moves (same as demo-desktop-stack-video).
demo-desktop-order-desk: demo-desktop-stack-video

# Desktop actions in the audit log, screenshots by reference, typed text redacted (#1165). Docker.
demo-desktop-audit:
    uv run python packages/runtime/demos/desktop_audit.py

# A desktop profile's approve: list makes chosen actions wait for a person (#1165). Docker.
demo-desktop-approve:
    uv run python packages/runtime/demos/desktop_approve.py

# Desktops end with their run; a rejection does what the profile's on_reject says (#1165). Docker.
demo-desktop-run-end:
    uv run python packages/runtime/demos/desktop_run_end.py

# Demo: disposable desktops over MCP: create, click, type, save, screenshot, destroy (needs docker).
demo-desktop:
    uv run python packages/runtime/demos/desktop_server.py

# Demo: a real model operates a disposable desktop through swarmkit desktop-server (needs docker + a key).
demo-desktop-agent provider="openrouter" model="moonshotai/kimi-k3":
    uv run python packages/runtime/demos/desktop_server.py --agent {{provider}} {{model}}

# Demo: a screenshot a tool returns reaches the model, which reads it (live: needs a key or a local Ollama).
demo-tool-image provider="openrouter" model="moonshotai/kimi-k3":
    uv run python packages/runtime/demos/tool_image_live.py {{provider}} {{model}}

# Approve a parked strict call from an AG-UI chat; the same job carries on (dots-operator.md §2).
demo-ag-ui-interrupt-resume:
    uv run python packages/runtime/demos/ag_ui_interrupt_resume.py

# Connect in chat: a call needing an unconnected account pauses the run; connecting resumes it.
demo-connect-in-chat:
    uv run python packages/runtime/demos/connect_in_chat.py

# Files in an AG-UI chat: an inline image reaches the model, every file is named, no URL is fetched.
demo-ag-ui-files:
    uv run python packages/runtime/demos/ag_ui_files.py

# `transport: http` reaches a streamable-HTTP server and an SSE one (#1212).
demo-mcp-http-transports:
    uv run python packages/runtime/demos/mcp_http_transports.py

# A run never gets another run's cached tool result (#1214).
demo-result-cache-scope:
    uv run python packages/runtime/demos/result_cache_scope.py

# Each chat's agent reaches only its own knowledge base: run-scoped MCP servers (#1209).
demo-run-scoped-mcp:
    uv run python packages/runtime/demos/run_scoped_mcp.py

# A desktop run's tool calls and screenshots on the AG-UI stream; attach replays them (needs docker).
demo-ag-ui-desktop-stream:
    uv run python packages/runtime/demos/ag_ui_desktop_stream.py

# An AG-UI run that parks for an approval ends its stream; the CLI answers; it resumes (#1198).
demo-ag-ui-parked-run:
    uv run python packages/runtime/demos/ag_ui_parked_run.py

# Demo: drive a running `swarmkit serve` over the AG-UI protocol (needs `swarmkit serve` in another terminal).
demo-ag-ui:
    uv run python examples/ag-ui/demo.py

demo-topology-schema:   (_demo-schema "topology")
demo-skill-schema:      (_demo-schema "skill")
demo-archetype-schema:  (_demo-schema "archetype")
demo-workspace-schema:  (_demo-schema "workspace")
demo-trigger-schema:    (_demo-schema "trigger")
demo-role-registry-schema: (_demo-schema "role-registry")
demo-approval-policy-schema: (_demo-schema "approval-policy")
demo-model-provider-schema: (_demo-schema "model-provider")

# Aggregate: run every per-artifact demo. Exit criterion for Milestone 0 —
# all core schemas exercised in both Python and TypeScript against committed
# valid + invalid fixtures.
demo-schema: demo-topology-schema demo-skill-schema demo-archetype-schema demo-workspace-schema demo-trigger-schema demo-role-registry-schema demo-approval-policy-schema demo-model-provider-schema

# Demo the retry envelope (retry-envelope-attribution.md): what a retried harness run receives,
# before and after — the version an agent refused as prompt injection, and the attributed one.
demo-retry-envelope:
    uv run python packages/runtime/demos/retry_envelope.py

# Fail if a package's content changed but its version did not — publish_if_new would skip it and
# the change would reach nobody (docs/notes/release-version-discipline.md). Run before tagging.
release-check:
    uv run python scripts/check_publishable.py

# Check the docs against the repo they describe: link targets, `just` targets, CLI commands,
# version numbers, reference-library counts, and any current-state doc still describing a removed
# feature. Design notes and dated posts are excluded — they are history, not claims about today.
# Build the docs and check every asset the built pages reference actually exists. Catches the
# class check-docs cannot: paths that only break once MkDocs has rewritten the markdown around them.
site-assets-check:
    @uvx --from mkdocs-material mkdocs build -q -d /tmp/swarmkit-site
    @uv run python scripts/check_site_assets.py /tmp/swarmkit-site

docs-check:
    uv run python scripts/check_docs.py

# Ask each MCP-backed skill's server whether the tool it names still exists. Three states:
# verified, broken, and unverifiable (needs a credential this environment does not have — reported
# honestly rather than passed silently). Only `broken` fails. See design/details/skill-catalogue.md.
skill-liveness workspace="reference":
    uv run python scripts/check_skill_liveness.py {{workspace}}

# Demo the jobs history page (jobs-history-ui.md): what /jobs and /jobs/history each return, and
# why a running job must not be printed by both.
demo-jobs-history:
    uv run python packages/runtime/demos/jobs_history.py

# Demo the A2A server (a2a-interop.md): the Agent Card, message/send, tasks/get|list, the refusal
# of a follow-up on a task, and message/stream over SSE — all against hello-swarm on mock.
demo-a2a-server:
    uv run python packages/runtime/demos/a2a_server.py

# Demo the `agent` skill (a2a-interop.md slice 3): a topology as a child run, then a remote agent
# over A2A (a second serve app), and the load-time refusal of a target that does not exist.
demo-agent-skill:
    uv run python packages/runtime/demos/agent_skill.py

# Demo output_schema on a harness executor (harness-output-schema.md): markdown against a declared
# schema, corrected through the harness; and a schema-less worker left alone.
demo-harness-output-schema:
    uv run python packages/runtime/demos/harness_output_schema.py

# Demo decision skills on a harness executor (harness-decision-skills.md): a `required: true`
# spec check that never ran on a harness, now failing markdown and re-invoking the harness.
demo-harness-decision-skills:
    uv run python packages/runtime/demos/harness_decision_skills.py

# Demo a named local operator (none-auth-named-operator.md): the same gate, refused for `anonymous`
# and resolvable for a named operator — identical authority, only the name differs.
demo-named-operator:
    uv run python packages/runtime/demos/named_local_operator.py

# Demo harness tool outcomes (harness-tool-outcomes.md): one FAILING tool call per bundled harness,
# in each harness's native protocol — traced as a checkmark before the fix, as an error after.
demo-harness-tool-outcomes:
    uv run python packages/runtime/demos/harness_tool_outcomes.py

# Demo the GitHub Copilot CLI adapter (#1091): a recorded run through the bundled adapter, usage from
# its exit report (#1090), and max_turns ending a denied-tool loop. `--live` runs the real binary.
demo-copilot-harness:
    uv run python packages/runtime/demos/copilot_harness.py

# Demo the gate funnel (slice 3): the validate->judge->approve subgraph + structural invariant,
# real multi-party approval, bounded retry, and retry-exhaustion escalation.
demo-gate-funnel:
    uv run python packages/runtime/demos/gate_funnel.py

# Demo who may resolve a role-task (pipeline-gate-approval-ui.md, slice 1): the resolver is the
# authenticated caller checked against the role registry — a body-supplied identity buys nothing.
demo-review-resolve:
    uv run python packages/runtime/demos/review_resolve_identity.py

# Demo role-task serialization + gate detail (pipeline-gate-approval-ui.md, slice 2): the fourth
# review kind, the kind/gate filters, and gate-status reporting the quorum the engine decided.
demo-role-task:
    uv run python packages/runtime/demos/role_task_serialization.py

# Demo slice_budget wired as a funnel validate layer (funnel-deterministic-validate.md): an
# over-budget diff drives the funnel's bounded retry, then escalates to the human approve.
demo-funnel-validate:
    uv run python packages/runtime/demos/funnel_slice_budget.py

# Demo cited_change wired as a funnel validate layer (funnel-deterministic-validate.md, step 2):
# the produced diff is threaded to the gate; an uncited change drives the retry, then escalates.
demo-funnel-cited-change:
    uv run python packages/runtime/demos/funnel_cited_change.py

# Demo governed memory (governed-memory.md, slice 1): a fact evolves in place over time — new /
# reinforce / update on one canonical row + an append-only change-log with a point-in-time read.
demo-governed-memory:
    uv run python packages/runtime/demos/governed_memory.py

# Demo the knowledge-curator reference topology + the memory-reconcile decision skill
# (governed-memory.md): a scripted skill output drives refine/contradict through the real path.
demo-knowledge-curator:
    uv run python packages/runtime/demos/knowledge_curator.py

# Demo the governed-memory persistence skill on a live compiled run (governed-memory.md): an agent
# carrying the skill emits candidates; the compiler hook writes them through the governed path.
demo-governed-memory-run:
    uv run python packages/runtime/demos/governed_memory_run.py

# Demo relevance-ranked retrieval for governed memory (governed-memory.md): TF-IDF by default,
# cosine similarity when an embedder is wired — queries surface the most relevant facts.
demo-governed-memory-search:
    uv run python packages/runtime/demos/governed_memory_search.py

# Demo the `swarmkit memory` CLI (governed-memory.md): search, get --history, quarantine, resolve —
# the same store + JSON as the serve /memory endpoints (one service seam).
demo-governed-memory-cli:
    uv run python packages/runtime/demos/governed_memory_cli.py

# Demo the recurring expert-persona repo audit (slice 6): a cron Trigger fires a read-only
# expert-reviewer panel (5 lenses). Prints the schedule → panel wiring; no model calls, no server.
demo-repo-audit:
    uv run python examples/sdlc-pipeline/demo_repo_audit.py

# Demo the runtime around a single model call: agent-as-data → run → trace (call graph, tokens,
# cost) → append-only audit report. Runs on the mock provider — no keys, no network. README shows
# how to record it as an asciinema cast for a demo/HN post.
demo-agentic-runtime:
    bash examples/agentic-runtime/demo.sh

# Demo comprehension-debt telemetry (slice 3): fast-approve signals from the audit log (report-only,
# never a gate), plus the disclosed deferred signals. Reads the example's .swarmkit audit store.
demo-comprehension:
    uv run swarmkit comprehension examples/sdlc-pipeline/workspace

# Demo cited-change (slice 5): the deterministic citation check — does a change-rationale cite the
# code its diff actually changed? Exits 1 on an uncited change (CI-gatable). No keys/server.
demo-cited-change:
    uv run swarmkit cited-change --rationale examples/sdlc-pipeline/fixtures/change-rationale.yaml --diff examples/sdlc-pipeline/fixtures/change.diff

# Demo slice-check (slice 7): measure a diff against a slice budget — keep changes reviewable.
# Exits 1 when over budget (CI-gatable). No keys/server.
demo-slice-check:
    uv run swarmkit slice-check --diff examples/sdlc-pipeline/fixtures/change.diff --max-diff-lines 400 --max-files 20

# Demo the one-app (OMS) bounded stage run (slice 4): intake -> design -> judge -> approval, with
# IAM scoping + the gate funnel + the agent-determination-only shape.
demo-sdlc-stage-run:
    uv run python examples/sdlc-pipeline/demo_oms_stage_run.py

# Demo the consolidated design across all three apps (slice 6): three per-app solution architects
# feed the integration-architect synthesizer, and the four-layer consolidated-design-approval funnel
# runs — validate -> judge -> the architect-reviewer harness review -> multi-party approval — with a
# route-back on a HIGH-severity harness finding. Deterministic, faked seams (no keys, no server).
demo-consolidated-design:
    uv run python examples/sdlc-pipeline/demo_consolidated_design.py

# Demo the harness build (slice 7) — the executor showcase: the `developer` HARNESS executor
# (`claude-code`, sandboxed) produces a candidate diff against a demo repo, and the `oms-code-review`
# funnel judges it — a clean review advances, a finding routes the critique back to the harness for a
# bounded revision before the OMS lead signs off. Deterministic: the real bundled claude-code adapter
# translates a scripted stream-json transcript; only the subprocess launch is faked (no keys/network).
demo-harness-build:
    uv run python examples/sdlc-pipeline/demo_harness_build.py

# Demo the feature-flag-cleanup case study (docs/site/case-studies/feature-flag-cleanup.md): a
# harness removes a stale flag in a worktree, the cleanup-review funnel judges the diff (route-back
# on a finding) and a human signs off. Deterministic — no keys, no network.
demo-flag-cleanup:
    uv run python examples/flag-cleanup/demo.py

# Demo cross-app SIT + PT against mock rigs + the pre-release security review (slice 8): the sit-qa
# e2e flows across oms/web/mobile, the pt-engineer's perf test judged by pt-analysis, and the
# security-review-approval funnel — the security-consultant harness review (HIGH finding routes back)
# then the infosec-lead sign-off. Deterministic, faked seams (no keys, no network, no server).
demo-sit-pt:
    uv run python examples/sdlc-pipeline/demo_sit_pt.py

# Demo the published fleet-enrollment protocol schemas (register/join + InstanceState, design 19):
# validate every committed protocol fixture + show the cross-file $ref enforcing nested state.
demo-protocol-schema:
    uv run python scripts/demo_protocol_schema.py

# Demo fleet identity (design 21): the register proof-of-possession handshake + TOFU pinning +
# rogue rejection, end to end against a live serve.
demo-fleet-identity:
    uv run python scripts/demo_fleet_identity.py

# Demo signed pushes (design 22): a fleet-signed deploy is applied; a tampered payload, an unsigned
# deploy (when required), or a replayed old signed deploy (downgrade guard) is rejected.
demo-signed-deploy:
    uv run python scripts/demo_signed_deploy.py

# Regenerate both pydantic models and TypeScript types from the canonical
# JSON Schemas. Run after any schema edit per
# docs/notes/schema-change-discipline.md.
# Regenerate llms-full.txt (the expanded single-file LLM corpus) + its published copy.
llms-full:
    uv run python scripts/build_llms_full.py

# Regenerate the changelog from the annotated git tags. Run after tagging a release.
changelog:
    uv run python scripts/build_changelog.py

schema-codegen: schema-codegen-py schema-codegen-ts

schema-codegen-py:
    uv run python scripts/codegen_pydantic.py

schema-codegen-ts:
    @pnpm --silent --filter @swarmkit/schema exec node scripts/codegen-types.mjs

# Drift check — regenerate and fail if the working tree is dirty. Used in CI.
schema-codegen-check: schema-codegen-py-check schema-codegen-ts-check

schema-codegen-py-check:
    uv run python scripts/codegen_pydantic.py
    @git diff --quiet --exit-code -- packages/schema/python/src/swarmkit_schema/models || (echo "pydantic codegen drift detected — run 'just schema-codegen-py' and commit the result" && git --no-pager diff --stat -- packages/schema/python/src/swarmkit_schema/models && exit 1)

schema-codegen-ts-check:
    @pnpm --silent --filter @swarmkit/schema exec node scripts/codegen-types.mjs
    @git diff --quiet --exit-code -- packages/schema/typescript/src/types || (echo "ts codegen drift detected — run 'just schema-codegen-ts' and commit the result" && git --no-pager diff --stat -- packages/schema/typescript/src/types && exit 1)

# Generate the control-plane UI's KNOWN_VERBS from the panel's canonical VERB_TIERS, then
# biome-format so the committed file is byte-stable against the linter.
codegen-verbs:
    uv run python scripts/codegen_verbs.py
    @pnpm --silent --filter @swarmkit/control-plane-ui exec biome format --write lib/generated/verbs.ts

# Drift check — regenerate the verb contract and fail if the working tree is dirty. Used in CI.
codegen-verbs-check: codegen-verbs
    @git diff --quiet --exit-code -- packages/control-plane-ui/lib/generated/verbs.ts || (echo "verb-contract codegen drift detected — run 'just codegen-verbs' and commit the result" && git --no-pager diff -- packages/control-plane-ui/lib/generated/verbs.ts && exit 1)

# Show a typed object loaded through the generated pydantic models.
demo-codegen:
    @uv run python scripts/demo_codegen.py
    @echo ""
    @pnpm --silent --filter @swarmkit/schema exec node scripts/demo-codegen.mjs

# Run `swarmkit validate` against representative valid + invalid workspaces
# and show the output a real user would see. First-time UX sanity check for
# task #31 (the CLI) and task #23 (human-readable errors).
demo-validate:
    @uv run python scripts/demo_validate.py

# M1 exit demo — resolve the hello-swarm example end-to-end. The broken
# variant is expected to exit 1; the leading `-` keeps just from failing.
demo-resolver:
    @echo "── examples/hello-swarm/workspace (valid) ───────────────────"
    @uv run swarmkit validate examples/hello-swarm/workspace --tree --no-color
    @echo ""
    @echo "── examples/hello-swarm/workspace-broken (deliberate typo) ──"
    -@uv run swarmkit validate examples/hello-swarm/workspace-broken --no-color

# Show the size and the first 60 lines of the knowledge pack against the
# hello-swarm example. Confirms task #24 end-to-end without dumping the
# full ~350 KB pack to the terminal.
demo-docs-pack:
    @echo "── pack size (valid workspace overlay) ──"
    @uv run swarmkit docs-pack examples/hello-swarm/workspace | wc -c
    @echo ""
    @echo "── pack head (broken workspace overlay) ──"
    @uv run swarmkit docs-pack examples/hello-swarm/workspace-broken | head -60

# Command packs — local commands as a skill implementation type. Demonstrates the
# five claims that matter, against the real runtime: a command runs; a hostile
# argument value stays one argv entry and executes nothing; readonly denies a
# declared write whatever it is called; the output ceiling fails instead of
# truncating; and a missing binary is caught at load with its name.
# Needs nothing installed — every command it runs is python3.
demo-command-packs:
    @uv run python examples/command-packs/demo.py

# An eval interrupted with Ctrl-C part-way through, then resumed: only the cases without a result
# run again, on the same eval run. No key, no network — the harness is a fake on PATH.
demo-eval-resume:
    @uv run python examples/eval-resume/demo.py

# The `reference` check: a known-good answer judged as data, not instructions (eval-capture.md).
# The judge is a real model, so this needs one provider key; it makes three short judge calls.
demo-eval-reference:
    @uv run python examples/eval-reference/demo.py

# A harness agent receives its archetype's prompt.system: natively on Claude Code, ahead of the
# statement on every other adapter (#1098). Fake harness, no key.
demo-harness-system-prompt:
    @uv run python examples/harness-system-prompt/demo.py

# Recorded runs become eval cases over serve, then catch a regression (eval-capture.md). The topology
# is a fake harness; the reference check's judge is a real model, so this needs one provider key.
demo-eval-capture:
    @uv run python examples/eval-capture/demo.py

# Eval sets edited, run, interrupted, resumed and diffed over serve's HTTP API (eval-on-serve.md).
demo-eval-serve:
    @uv run python examples/eval-serve/demo.py

# A token that expires mid-session is refreshed at the point of use, so every entry point —
# run, chat, serve, mcp-serve — gets a live credential without asking for one.
demo-oauth-refresh:
    @uv run python examples/oauth-refresh/demo.py

# An application receiving SwarmKit events and deciding who to tell. Reconciles from a cursor on
# startup, so a push it missed while down is recovered rather than lost.
demo-event-consumer:
    @uv run python examples/event-consumer/consumer.py --serve http://127.0.0.1:8000 --port 9000

# The customer-facing demo: a swarm defined as data, parking on a human gate, resumed by their
# decision, with a durable record of who approved what. No API keys, no network.
demo-showcase:
    @uv run python examples/showcase/demo.py

# The tutorial capstone (docs/site/tutorials): the showcase plus attachments, a command pack, an
# agent skill, pack:workspace, this instance as an A2A agent, the operator's reads and a stop — every
# level's feature an application reaches over HTTP, in one run on the mock provider.
demo-capstone:
    @uv run python examples/capstone/demo.py

# M3 exit demo — run the hello-swarm topology end-to-end. Uses whichever
# model provider env vars are set (SWARMKIT_PROVIDER + SWARMKIT_MODEL,
# or falls back to the agent's declared provider). The supervisor
# delegates to the greeter, and the greeter calls the hello-world MCP
# tool that's launched as a stdio subprocess by the runtime.
demo-run:
    @echo "── swarmkit run (hello-swarm) ──"
    @uv run swarmkit run examples/hello-swarm/workspace hello --input "Greet the engineering team" --no-color

# M6 exit demo — Code Review Swarm reviews a PR on delivstat/swarmkit.
# Requires GITHUB_TOKEN + a model provider (SWARMKIT_PROVIDER/SWARMKIT_MODEL).
# The three-leader swarm (engineering, QA, ops) fetches PR data via
# GitHub MCP, analyses code quality + security + test coverage + deploy
# risk, and synthesises a final review verdict.
demo-code-review:
    @echo "── swarmkit run (code-review-swarm) ──"
    @uv run swarmkit run reference/ code-review --input "Review PR #49 on the repo delivstat/swarmkit. Fetch the PR details and provide a code review." --no-color

# Persistent OAuth clients demo — register a Google-style client once, then drive a full
# login round-trip through the runtime's OAuth routes against a mock provider.
# Proves the client_secret stays encrypted at rest and never crosses the HTTP boundary.
demo-oauth-desktop:
    uv run python examples/oauth-persistent-client/demo.py

# skill ↔ credential reverse index — shows that /api/oauth/my-credentials carries a
# `used_by` list of skills requiring each credential, with explicit requires_credentials
# and the mcp_tool fallback both resolving.
demo-skill-requires-credentials:
    uv run python examples/skill-requires-credentials/demo.py

# Build the Docker sandbox image for sandboxed MCP servers (design §8.8).
# Swarm-authored servers run inside this container with --network=none.
build-sandbox-image:
    docker build -t swarmkit-mcp-sandbox docker/mcp-sandbox/

# Quickstart runtime CLI
run *args:
    uv run swarmkit {{args}}

# ---- DOT reference app (reference/apps/dot) ----

# Boot DOT alone (connects to an external runtime whose URL + token sit in .env).
dot-up:
    docker compose -f reference/apps/dot/docker-compose.yml up -d

# Boot DOT + a bundled swarmkit-runtime container on the same host.
dot-up-all:
    docker compose -f reference/apps/dot/docker-compose.yml --profile all-in-one up -d

dot-down:
    docker compose -f reference/apps/dot/docker-compose.yml down

dot-logs:
    docker compose -f reference/apps/dot/docker-compose.yml logs -f dot

# Standalone dev stack: Next.js dev server + the mock SwarmKit runtime, both backgrounded.
# Lets you demo DOT without the real runtime (design/details/dot-app.md Q4 default (b)).
dot-dev:
    cd reference/apps/dot && pnpm install
    cd reference/apps/dot && pnpm mock-runtime &
    cd reference/apps/dot && pnpm dev

# ---- Cleanup ----

clean:
    find . -type d -name __pycache__ -prune -exec rm -rf {} +
    find . -type d -name .pytest_cache -prune -exec rm -rf {} +
    find . -type d -name .mypy_cache -prune -exec rm -rf {} +
    find . -type d -name .ruff_cache -prune -exec rm -rf {} +
    find . -type d -name node_modules -prune -exec rm -rf {} +
    find . -type d -name .next -prune -exec rm -rf {} +
    find . -type d -name dist -prune -exec rm -rf {} +
    find . -type d -name build -prune -exec rm -rf {} +
