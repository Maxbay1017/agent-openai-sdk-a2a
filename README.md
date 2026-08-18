# ai-schedule-openai-a2a

A2A (Agent-to-Agent, protocol 1.0) **Remote Agent Server** backed by the OpenAI
Agents SDK. Implements the minimal API contract in
[`docs/a2a-minimal-api-contract.zh - 初稿1.2.md`](docs/a2a-minimal-api-contract.zh%20-%20初稿1.2.md) for
the AI Schedule supervisor layer.

## Endpoint layout

The agent is reachable over HTTP+JSON at:

```text
POST http://<host>:<port>/<agent-name>/message:stream
```

- `<agent-name>` defaults to `knowledge-agent` (configurable via
  `A2A_AGENT_NAME`), the stable kebab-case registry name.
- The Agent Card is served at both
  `/.well-known/agent-card.json` and
  `/<agent-name>/.well-known/agent-card.json`; the official A2A SDK client
  resolves it from the interface URL and appends `/message:stream`.
- Legacy mounts (`/a2a/rest`, `/a2a/jsonrpc`) stay available for existing
  clients.

## Wire contract (summary)

- **First message** omits `message.taskId`; the Remote Agent Server creates its
  own Task ID. The first SSE frame is the Task snapshot
  (`TASK_STATE_SUBMITTED`), followed by `WORKING` and then either a protocol
  terminal state or an explicitly non-terminal open stream.
- **Continuations** reuse `message.taskId` / `message.contextId`; the stream
  starts directly with a `statusUpdate`.
- **Text streaming** forwards each model text delta immediately as a
  `TASK_STATE_WORKING` `statusUpdate`. The executor does not wait for the
  Runner's final output before publishing text, and it does not expose the
  structured-output JSON envelope to A2A clients.
- **Sandbox continuity** keeps one live `SandboxSession` per `contextId`, even
  when that Context contains multiple Task IDs. Runs in the same Context are
  serialized against that Session; each run checkpoints its workspace, while
  the live Session is released only when the application runtime closes.
- **Artifacts** are written only when the Agent explicitly produces an
  `AgentArtifact`. They are then stored under
  `metadata.aiSchedule.artifactOutputDirectory/<server-task-id>/` and reported
  with relative URL parts. Supplying the directory alone does not create an
  artifact or force an `artifactUpdate`. Text-only responses remain in
  `TASK_STATE_WORKING`; the SSE subscription stays open while the Task queue
  remains available for later `continuation=user_input` messages. They do not
  complete the Task.
- **Workflow stages** (`executionScope=workflow_stage`) seal the stage artifact
  and pause with `TASK_STATE_INPUT_REQUIRED` +
  `metadata.aiSchedule.inputPurpose=stage_review`; the supervisor continues
  with `continuation=accept` (completes) or `continuation=revision` (re-runs,
  new artifact with `supersedesArtifactId` lineage). Accepted upstream
  artifacts arrive via `input_artifacts` in the Data Part.
- Requests without an `A2A-Version` header are treated as protocol 1.0.

## Configuration

| Env var | Default | Meaning |
| --- | --- | --- |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL` | – | OpenAI-compatible model endpoint |
| `A2A_PUBLIC_BASE_URL` | `http://192.168.65.12:8000` | Public base written into the Agent Card |
| `A2A_AGENT_NAME` | `knowledge-agent` | Agent name / URL path prefix |
| `A2A_WORKSPACE_ROOT` | project root | Root for logical `workspace/...` paths |

The standalone Log API is `GET /api/log/<contextId>`. It returns all lines from
`workspace/<contextId>/log/roles/<agent>.log`; a missing context or log file is a
successful response with an empty array.

An Agent that intentionally produces a business file returns
an explicit structured artifact declaration pointing at an existing Sandbox
workspace file. The A2A executor reads only those declared files and converts
them to `AgentArtifact` values. A plain text result contains no artifact by
design and keeps the Task working until a sealed Artifact is reported.

> The agent itself (a `SandboxAgent`) needs a reachable Docker daemon for its
> hosted tools. Without one the service still starts and serves the A2A wire
> protocol, but agent execution fails inside the stream.

## Development

```sh
uv sync            # install incl. dev group (pytest, pytest-asyncio)
uv run pytest -q   # contract tests
uv run uvicorn main:app --host 0.0.0.0 --port 8001
```

## Minimal ChatKit web UI

The ChatKit frontend lives in [`web/`](web/README.md). Its `/chatkit` endpoint
is part of the existing `app/` backend and reuses the shared `AgentRuntime`,
`app/agents/client.py`, and root `.env`. The API key never reaches the browser.
