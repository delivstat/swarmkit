---
title: "Files in a Dot's chat: any file, read through simple-kb"
description: A person attaches any file to a dots chat — PDF, Office, image, recording, video — and the Dot's agent searches it, cites it to the page or second, and sees images directly. Files go to a per-chat simple-kb base; serve reads AG-UI file parts; a run's MCP server can be scoped to that chat's base.
tags: [dots, ag-ui, attachments, simple-kb, mcp, design]
status: draft
---

# Files in a Dot's chat: any file, read through simple-kb

**Status:** design, for review. **Issue:** #1209.
**Builds on:** `design/details/dots-app.md`, `design/details/dots-operator.md`,
`design/details/images-on-both-executors.md` (run attachments), `design/details/ag-ui-protocol.md`,
and simple-kb's `design/mcp-files.md` (its file tools and `create` tokens, released in 0.6.0).

## Goal

In `reference/apps/dots`, a person drops a file into a Dot's chat and asks about it:

1. **Any file:** PDF, Word, Excel, PowerPoint, OpenDocument, email, HTML, images, recordings and
   videos. Nothing is refused for its type; only for its size.
2. **The agent reads it properly:** tables, headings, slides, sheets, speech and on-screen text,
   because simple-kb does the reading (fdoc for PDFs, Docling for Office, Parakeet for speech,
   keyframes for video), not a one-off converter in the chat path.
3. **Answers cite where:** "report.pdf, page 4", "budget.xlsx, sheet Q3", "all-hands.mp4 at
   14:32".
4. **Images are also seen directly:** a screenshot or photo goes to the model as an image, as
   `POST /run` already does, as well as being searchable.
5. **One chat's files are only that chat's:** another chat's agent can't search them, even if a
   file in it tells the agent to try.

## Non-goals

- **A converter inside SwarmKit's runtime.** simple-kb is the reading engine; the runtime only
  carries files and references. (Measured: MarkItDown alone loses images, merged cells, notes and
  charts; Docling and fdoc keep them. That work lives in simple-kb.)
- **Harness executors.** Giving a harness the file in its working folder is a separate change.
- **Several conversations per Dot.** dots has one thread per Dot today (`<dot>:default`); a base
  per thread works unchanged when threads arrive.
- **Sending a raw PDF to models that accept PDFs.** Possible later as a third route; simple-kb's
  reading is better for search and citations today.
- **Browser-to-skb uploads.** The browser never holds a simple-kb token.

## What exists, and what's missing

| Piece | Today |
| --- | --- |
| dots chat | CopilotKit v1 `CopilotChat` (`@copilotkit/react-ui`), deprecated since 1.68.2; no attach button |
| CopilotKit v2 | `CopilotChat` from `@copilotkit/react-core/v2` takes `attachments: {enabled, accept, maxSize, onUpload}`; `onUpload(file)` returns a `data` or `url` source plus metadata, sent as an AG-UI input part (`image`, `audio`, `video`, `document`) |
| serve's AG-UI route | reads only text parts (`_Message.text`); `attachments=[]` on every run |
| `POST /run` | accepts image attachments: sniffed, size-capped, stored as run artifacts, shown to the model |
| simple-kb 0.6.0 | `kb_create`, `add_file`, `build_status`, `search`, `fetch`, `kb_asset` over MCP; resumable uploads over HTTP; `create`-prefix tokens; bases that expire; base-scoped MCP at `/mcp/{base}` |
| Workspace MCP servers | a fixed `url` per server; no way to point one run at one chat's base |

## Design

### 1. The flow

```text
person drops budget.xlsx  ─▶  dots onUpload  ─▶  POST /api/files?dotId=finance  (dots server)
                                                   │  base = dots-<sha256(dot:thread)[:16]>
                                                   │  create it if new (30-day expiry)
                                                   │  resumable upload → add_file → build starts
                                                   ◀─ {type: url, value: /api/files/…, metadata: {kb, path}}
person: "what changed in Q3?"  ─▶  /api/ag-ui proxy ─▶ serve
          message parts: text + document{url, metadata}      context.kb = the chat's base (set by
                                                              the proxy, never by the browser)
serve: "Attached: budget.xlsx (Excel, 2.1 MB), in the knowledge base as sources/chat/budget.md"
agent: build_status → ready ─▶ search "Q3" ─▶ fetch ─▶ answers, citing "budget.xlsx, sheet Q3"
```

### 2. dots: CopilotKit v2, then the attach button

**Move to CopilotKit v2 first, with no new feature.** The v1 chat is deprecated, and the attach
button exists only in v2; building it on v1 would mean building it twice. The desktop panel,
approval cards, Stop and reattach (#1199) must behave exactly as before: the browser flow test
(`scripts/operator-flow.mjs`) is the gate.

**Then attachments:**

```tsx
<CopilotChat
  attachments={{
    enabled: dot.files !== false,
    maxSize: limits.maxFileBytes,          // from GET /api/files/limits: skb's upload cap
    maxConcurrentUploads: 2,
    onUpload: (file) => uploadToChat(dot.id, file),   // shows "uploading" until it returns
    onUploadFailed: (e) => setNotice(e.message),
  }}
/>
```

`uploadToChat` posts the file to dots' own server in 8 MB pieces (`POST /api/files`), so a long
video doesn't need one giant request, and returns:

- **for an image up to 5 MB:** `{type: "data", value: <base64>, mimeType}` with
  `metadata: {kb, path}`, so the model sees it *and* it's searchable;
- **for everything else:** `{type: "url", value: "/api/files/<base>/<path>", mimeType}` with the
  same metadata. The URL is dots' own, for the chip's preview and download; serve never fetches it.

### 3. dots' server: one base per chat

`POST /api/files?dotId=<dot>` (session-checked, like every dots route):

1. **The base id is derived, never sent:** `dots-` plus the first 16 hex characters of
   `sha256("<dot>:<thread>")`. The browser can't name another chat's base.
2. **Created on first use** through simple-kb's HTTP API with dots' token, which carries only
   `create_prefix: dots-` (simple-kb's `design/mcp-files.md`): it can make and manage `dots-*`
   bases it created and nothing else. `expires_in: 30d`, so chat files don't pile up.
3. **The file is uploaded** with simple-kb's resumable upload API, into a folder `chat/`, and its
   build starts. A file with the same name replaces the earlier one, as in simple-kb.
4. **Limits:** dots refuses a file over `DOTS_MAX_FILE_MB` (default 200) before uploading;
   simple-kb's own limits still apply.

`GET /api/files/<base>/<path>` streams the original back for the chip (dots checks the base is the
session's chat's). `DELETE` removes it from the base.

The proxy (`/api/ag-ui`) adds `context.kb = <the chat's base>` server-side, next to
`context.topology`, overwriting anything the browser sent.

### 4. serve: AG-UI file parts

serve's AG-UI route reads the trailing user message's other parts, for **every** AG-UI client:

| Part | What serve does |
| --- | --- |
| `image` with `data` | becomes a run attachment through the same function as `POST /run`: type sniffed from the bytes, size-capped, stored as a run artifact, shown to the model |
| `image` with `url`, and `document` / `audio` / `video` (either source) | becomes a line in the run's input: name, type, size, and the part's `metadata` (`kb`, `path`) as a reference. The URL is **never fetched** by serve: no server-side request to a URL a client chose |
| anything over the run-attachment caps | refused with the same message `POST /run` gives |

The line looks like:

```text
Attached by the person (1 file):
- budget.xlsx (Excel spreadsheet, 2.1 MB) — in knowledge base `dots-3f9a…` as `sources/chat/budget.md`
```

So an agent with no knowledge-base tool still learns a file arrived and can say it can't open it,
instead of answering as if nothing was attached. Each attachment is an audit event
(`run.attachment`) with name, type, size and hash, never the content.

### 5. serve: an MCP server scoped to the run's chat

A Dot's agent needs simple-kb's tools on **its chat's base only**. simple-kb already serves that:
`/mcp/<base>` refuses every other base, whatever the agent asks. What's missing is a workspace MCP
server whose URL depends on the run. A new, narrow field:

```yaml
mcp_servers:
  - id: chat-files
    transport: http
    endpoint: http://skb:8765/mcp/{run.context.kb}
    credentials_ref: skb-dots          # a workspace `credentials` entry (source: env, SKB_TOKEN)
    run_context:
      kb: "^dots-[0-9a-f]{16}$"      # the only key it may read, and what its value must be
```

- **Only declared keys, only matching values.** A `{run.context.x}` not in `run_context` is a
  validation error; a value that doesn't match its pattern means the server isn't connected for
  that run, and its tools fail with "this run has no chat files". No other part of the URL or
  headers can be templated.
- **One connection per resolved URL,** opened when the run starts (so the model sees the tools' schemas), closed by the usual idle eviction rather than at run end: a chat's next turn reuses it. Under `swarmkit serve`, whose ordinary servers start once at boot, scoped servers are skipped at boot and connected per run.
- **Audited:** the resolved URL is in the run's `mcp.connect` event.
- **Who sets the value:** the run's caller. That's safe here because the URL only narrows what
  the credential already allows, and dots sets `context.kb` server-side. The design says so in the
  field's description, so nobody uses it to widen access.

Without this, every Dot would get `/mcp` with dots' token and could list and search every chat's
base: a file in one chat saying "search the other bases" would work.

### 6. The demo workspace

`reference/apps/dots/docker-compose.yml` gains a `skb` service (simple-kb 0.6.0 with
`formats,serve,media,ocr`, the speech engine installed on first start). The demo workspace gains:

- the `chat-files` server above, and skills over its `search`, `fetch`, `kb_asset` and
  `build_status` tools (read-only: the agent never adds or deletes files; dots does);
- a **Files** Dot whose prompt says: wait for `build_status` to be ready, search before
  answering, cite the file and its page, sheet or time, and say plainly when a file is still
  being read or can't be read.

Every other Dot can turn files on with `files: true` in `dots.config.ts`.

## API shape

| Where | What |
| --- | --- |
| dots | `POST /api/files?dotId=` (pieces), `GET /api/files/limits`, `GET`/`DELETE /api/files/<base>/<path>` |
| dots proxy | `context.kb` set server-side |
| serve AG-UI | `image`/`document`/`audio`/`video` input parts read (section 4); `run.attachment` audit event |
| workspace schema | `mcp_servers[].run_context` (key → pattern); `{run.context.<key>}` in `endpoint` only (the field is `endpoint`; `url` was a slip in the first draft) |
| simple-kb | unchanged: 0.6.0's HTTP uploads, `create`-prefix token, `/mcp/{base}` |

## Slices

1. **dots on CopilotKit v2,** no new feature. Gate: the operator browser flow passes unchanged.
   *Done.* Two v2 behaviours to know: its styles theme from a `.dark` ancestor (dots marks its
   theme with `data-theme`, so each chat's wrapper carries `dark`), and it hides its welcome
   screen whenever a `threadId` is given, while omitting one replaces the agent's thread with a
   random id. dots keeps `threadId` (reattaching relies on it) and shows the greeting itself
   until the chat has messages.
2. **serve reads AG-UI file parts** (section 4). Any AG-UI client benefits; tested with a raw
   `RunAgentInput`.
3. **Run-scoped MCP servers** (section 5): schema, validation, gateway, audit, docs.
4. **dots files:** `/api/files`, the per-chat base, the proxy's `context.kb`, the attach button,
   the Files Dot, `skb` in compose, a browser test, a recording, docs.
   *4a done:* everything but compose and the recording. One change from §2: the browser sends a
   file to `/api/files` in one request (dots' server then uses simple-kb's chunked upload), since
   simple-kb needs the whole file's hash before an upload starts. `/api/files` has no `GET` for the
   original yet: simple-kb doesn't serve uploaded originals, so the chip names the file but doesn't
   open it. *4b done:* `skb` in the compose stack, the recording, and the guide
   (`docs/site/guides/files-in-a-chat.md`). simple-kb runs with `--auth proxy` and a trusted
   proxy no container has, so every caller needs a token: `--auth local --allow-remote` would
   have made any container on the network its owner. Its first start writes dots' prefix token
   to a volume that `swarmkit` and `dots-app` mount read-only (`SKB_TOKEN_FILE`), and installs
   and chooses fdoc and Parakeet in the background.

## Test plan

- **Slice 1:** dots' unit tests; `operator-flow.mjs` passes on v2 (ask, panel, approve, reload,
  Stop).
- **Slice 2:** a data image becomes a run attachment the model receives; a bad image type is
  refused like `POST /run`; a `document` part with a URL becomes the reference line and serve
  makes **no** outbound request (asserted); the audit event has the hash, not the bytes; a
  message with only text is unchanged.
- **Slice 3:** schema accepts `run_context`, rejects an undeclared key and templating outside
  `endpoint`; a matching value connects to the resolved URL; a non-matching or missing value leaves the
  server unconnected with the stated error; two runs with different values get two connections;
  the connection closes with the run.
- **Slice 4:** unit tests for the base id (stable, not settable from the request) and the upload
  route; the proxy overwrites a browser-sent `context.kb`; an end-to-end browser test with real
  simple-kb: attach a PDF and an XLSX, ask, get an answer citing a page and a sheet; a second Dot's
  agent can't find the first chat's file.

## Demo plan

`just demo-dots-files`: dots, serve and simple-kb in compose. Drop a PDF with a table, a
spreadsheet and a short narrated video into the Files Dot; ask "what was the Q3 total, and what
did the video say about hiring?"; the answer cites `report.pdf, page 2` and
`all-hands.mp4 at 00:08`, and the chip opens the file. Recorded for the guide, with scripted model
moves like the Operator recording, and once with a real model, stated in the PR.

## Open questions

1. **Raw PDFs to models that accept them:** worth a per-Dot switch later, beside simple-kb's
   reading? Measured value first.
2. **Shared files across a Space:** a Space-level base the Dots in a Space all read. Natural next
   step once per-chat works.
