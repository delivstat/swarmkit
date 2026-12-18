# Answer from files attached in a chat

A person attaches files in a chat (a PDF, a spreadsheet, a recording) and asks about them. The agent answers from those files only, and cites the file and where in it. This guide wires that up with [simple-kb](https://pypi.org/project/simple-kb/) as the reader and a [server scoped to the run](../reference/workspace.md#servers-scoped-to-the-run), so each chat's agent can reach that chat's files and nothing else.

The dots reference app does exactly this. Its Files Dot is the worked example below (`reference/apps/dots`, design `design/details/dots-files.md`).

<video controls muted playsinline width="100%" src="../../img/dots/files-dot.mp4"></video>

*Attach a file, ask, get a cited answer. Real simple-kb and real serve; the agent's tool calls are scripted so the recording needs no model.*

## How the pieces fit

| Step | Who | What |
| --- | --- | --- |
| 1. Attach | your app's server | puts the file in a base of the chat's own, `dots-<hash of the chat>`, through simple-kb's upload API, and starts its build |
| 2. Ask | your app's server | sends the message to `POST /ag-ui/{topology}` with `context.kb` set to that base |
| 3. Answer | the agent | calls the workspace's `chat-files` server, whose endpoint reads `{run.context.kb}`: it searches that base and cites what it found |

The browser never names a base: your server derives it from the chat and overwrites any `kb` the browser sends. The run can only reach the base in its `context.kb`, and only if the value matches the pattern the workspace declares.

## 1. Run simple-kb with a scoped token

```bash
pip install "simple-kb[serve,formats,ocr,media]"   # PDFs, Office files, images, recordings
skb token create my-app --create-prefix chat-        # prints the token once: store it
skb serve --host 0.0.0.0 --auth proxy --trusted-proxy 127.0.0.2/32
```

- **`--create-prefix chat-`:** the token can create bases whose names start `chat-`, and reach only the bases it created. It can't read or change any other base on that simple-kb.
- **`--auth proxy` with an unused trusted proxy:** every caller needs a token, the local machine included. Don't use `--auth local --allow-remote` here: that makes anyone who can reach the server its owner, so the scoped token would protect nothing.
- **Engines:** `skb engines install fdoc` reads PDFs' tables and headings; `skb engines install speech` transcribes recordings. Without them, PDFs use the built-in reader and recordings wait for the engine.

The dots compose stack does all of this on its first start (`reference/apps/dots/skb/start.sh`) and shares the token through a volume.

## 2. Declare the server, scoped to the run

```yaml
# workspace.yaml
mcp_servers:
  - id: chat-files
    transport: http
    endpoint: ${SKB_URL:-http://skb:8765}/mcp/{run.context.kb}
    credentials_ref: skb-chat          # the name of an entry under `credentials`
    permission: cautious
    run_context:
      kb: "^chat-[0-9a-f]{16}$"        # the run's value must match this in full

credentials:
  skb-chat:
    source: env
    config:
      env: SKB_TOKEN
```

- **`credentials_ref`** is the bare name of a `credentials` entry, not `env:VAR`.
- **The pattern** is your safety net: a run without a `kb`, or with one that doesn't match, can't connect at all.

Then give the agent read-only skills over the server's tools. The dots workspace uses four: `build_status`, `list_files`, `search` and `fetch` (`reference/apps/dots/demo-workspace/skills/chat-files-*.yaml`). Leave the write tools out; the app adds and removes files, not the agent.

## 3. Tell the agent to wait, search and cite

A file isn't searchable until its build finishes, which for a long recording takes minutes. The Files topology's prompt (`reference/apps/dots/demo-workspace/topologies/files.yaml`) asks the agent to:

1. Check `build_status` first, and say so if a file is still being read.
2. Search before answering, and answer only from what it found.
3. Cite the file and where in it: a page, a sheet, a heading or a timestamp.
4. Say plainly when a file couldn't be read.

## 4. Upload from your app, and set `context.kb`

Upload with simple-kb's resumable API. The whole file's SHA-256 is needed before the upload starts:

```text
POST /v1/bases                          {"id": "chat-…", "description": "…", "build": false, "expires_days": 30}   409 = already there
POST /v1/bases/chat-…/uploads           {"name": "q3.pdf", "size": 1234, "sha256": "…", "folder": "chat"}
PUT  /v1/uploads/{upload_id}/chunks/{i}  each chunk_size piece
POST /v1/uploads/{upload_id}/complete?build=true
```

Every call carries `Authorization: Bearer <token>`. dots does this in `lib/chat-files.ts`, behind its own `/api/files` route.

When the person sends a message, put the base in the AG-UI run's `context`:

```json
{"threadId": "…", "messages": [...], "context": [{"description": "kb", "value": "chat-3f9a…"}]}
```

`context` may be the spec's list or a plain object; each entry becomes the run label `context.<key>`. dots' proxy (`app/api/ag-ui/route.ts`) sets it server-side for every message, so a person can't point their chat at someone else's base.

## Checking it

- **Without a model:** `packages/runtime/demos/dots_files_serve.py` starts simple-kb and serve with a scripted agent. `reference/apps/dots/scripts/files-flow.mjs` attaches a file, asks, and checks the cited answer in a browser.
- **Scoping:** a run whose `context.kb` doesn't match the pattern gets a tool error naming the pattern, and nothing is sent to simple-kb.

## Limits

- **Originals aren't served back.** simple-kb doesn't return uploaded files, so the chat shows the file's name but can't open it.
- **Recordings take time.** Transcribing runs at roughly a third of real time on a CPU; the agent says the file is still being read until it's done.
- **One base per chat** expires after 30 days unless your app renews it.
