# AI Schedule Remote Agent Server A2A 最小 API 规范

本项目按 A2A `1.0`、HTTP+JSON 实现，流式响应使用 SSE。本文与
`a2a-minimal-api-contract.zh - 初稿1.2.md` 对齐。

## 1. Endpoint 与 Agent Card

Remote Agent 的 base URL 为：

```text
http://<private-ip>:<port>/<remote-agent-name>
```

流式入口为：

```http
POST {baseurl}/message:stream
Content-Type: application/json
Accept: text/event-stream
```

Agent Card 的 `supportedInterfaces[].url` 必须填写不含 `/message:stream` 的
完整 base URL，例如 `http://10.64.106.5:8024/knowledge-extractor`。

本项目同时保留 `/a2a/rest` 和 `/a2a/jsonrpc` 兼容入口；新接入应使用
`/<remote-agent-name>/message:stream`。

## 2. 请求语义

最小请求包含 `message.messageId`、`message.contextId`、`message.role` 和
`message.parts`。首次创建 Remote Task 时不发送 `message.taskId`，由 Server
生成并在第一帧返回自己的 Task ID。同一 `contextId` 可以有多个 Task；不同
Agent 或 Workflow Stage 不要求共享 Task ID。

后续用户输入、Stage Review 接受或修订必须携带当前 Server `taskId`，并使用
新的 `messageId`，保持相同的 `contextId`。新 Stage 的首次调用不携带上一个
Stage 的 `taskId`。

业务扩展字段位于 `metadata.aiSchedule`：

```json
{
  "executionScope": "standalone_remote_delegation",
  "workflowStage": "analyzer",
  "stageAttemptId": "session-1:analyzer:revision-0",
  "artifactOutputDirectory": "workspace/context-001/artifact/analyzer-agent"
}
```

`frontendTaskId`、`workflowId`、`workflowSessionId` 和 `workflowTaskId` 不是
A2A `taskId`；Remote Agent Server 不使用它们创建 Task。`file_dir` 只表示
用户输入文件，Supervisor Layer 应把它转换为 URL Part，不要把它当作产物。

Workflow Data Part 使用 `workflow_task`；下游 Stage 只在确有上游产物时发送
`input_artifacts`，不发送空数组，也不再发送 `input_artifact_ids`。Handoff
依据 `artifact_id`、Artifact URL 和契约，不依据上下游 Task ID 相等。

## 3. Task Lifecycle SSE

每个 SSE `data:` 行都是一个完整的 A2A StreamResponse，且只能包含
`task`、`statusUpdate`、`artifactUpdate` 三者之一。首次 Task 的第一帧是：

```json
{
  "task": {
    "id": "server-task-1",
    "contextId": "context-001",
    "status": {"state": "TASK_STATE_SUBMITTED"}
  }
}
```

正常执行依次返回 `TASK_STATE_WORKING`、可选的 `artifactUpdate`，以及
`TASK_STATE_COMPLETED`。只有已报告 sealed Artifact 的任务才可以发送
`TASK_STATE_COMPLETED`；没有产物的文字回复仍处于对话处理中，应保持
`TASK_STATE_WORKING`，等待后续用户消息。失败、拒绝和取消分别使用 `TASK_STATE_FAILED`、
`TASK_STATE_REJECTED`、`TASK_STATE_CANCELED`。私网 HTTP 阶段不返回
`TASK_STATE_AUTH_REQUIRED`。

`statusUpdate.status.message` 只能用于进度、提问、失败原因或完成摘要；它的
`role` 必须为 `ROLE_AGENT`，`messageId` 由 Server 新生成，且不重复携带
`taskId`、`contextId`。`TASK_STATE_INPUT_REQUIRED` 必须带提示消息，并在
外层 metadata 中声明 `inputPurpose=user_input` 或 `stage_review`。

### 3.7 思考内容（Reasoning）标记

Agent 的思考/推理过程（chain-of-thought，简称 CoT）与面向用户的正文一样
通过 `status.message`（或独立 `message` 事件）下发，两者用消息级标记区分：
在消息的 `metadata.aiSchedule.messageKind` 中标记：

```json
{
  "statusUpdate": {
    "taskId": "task-001",
    "contextId": "context-001",
    "status": {
      "state": "TASK_STATE_WORKING",
      "message": {
        "messageId": "message-thinking-001",
        "role": "ROLE_AGENT",
        "parts": [
          { "text": "[思考-Stage1功能收集阶段] 用户明确了工具类型……" }
        ],
        "metadata": {
          "aiSchedule": { "messageKind": "reasoning" }
        }
      }
    }
  }
}
```

`messageKind: "reasoning"` 表示该消息内容是 Agent 的思考过程，不是面向
用户的正文；缺省（不携带）表示普通消息。思考消息与普通消息遵守相同的
`messageId`、`taskId`、`contextId` 规则，同一思考消息的所有相关帧标记保持
一致。Supervisor Layer 收到该标记后，归一化为前端 SSE `message` 帧的
`thinking: true` 字段；前端以可折叠"思考"面板展示，不作为普通正文。

## 4. Artifact 与 artifactOutputDirectory

`artifactOutputDirectory` 是 Supervisor Layer 提供的目录配置，不是产物，
也不表示“只要字段存在就必须生成文件”。Agent 只有在业务上明确产生
`AgentArtifact` 时，Server 才会消费该字段并持久化文件、发送 `artifactUpdate`。
只有文字回复时，即使字段存在，也不创建 artifact 目录、不发送
`artifactUpdate`，Task 保持 `TASK_STATE_WORKING`，不能发送
`TASK_STATE_COMPLETED`。

当 Agent 确实产生 Artifact 时：

1. `artifactOutputDirectory` 必须是 `workspace/<contextId>/artifact/<remote-agent>`，不能跨 Workspace；
2. Server 在其下创建当前 Server `taskId` 子目录；
3. 文件写入 `<artifactOutputDirectory>/<taskId>/`，URL Part 使用同一逻辑路径；
4. 正式产物通过 `artifactUpdate` 报告，不能用 `status.message` 替代；
5. 日志不是 Artifact，除非日志本身就是用户要求的业务产物。

单块产物的字段语义为 `append=false`、`lastChunk=true`（proto3 默认值可能
在 JSON 中省略）。修订必须创建新的 `artifactId`，并通过
`artifact.metadata.aiSchedule.supersedesArtifactId` 声明来源；同一 Task 目录
内不得覆盖旧文件。

Workflow Stage 如果确实产生候选 Artifact，应先发送 sealed 的
`artifactUpdate`，再发送 `TASK_STATE_INPUT_REQUIRED` + `inputPurpose=stage_review`。
接受使用 `continuation=accept` 和 `candidate_artifact_id`；修订使用
`continuation=revision`、反馈、来源 Artifact ID 和新的 `stageAttemptId`。
审核完成前不要发送 `TASK_STATE_COMPLETED`。

## 5. Workspace Schema

```text
workspace/
└── <contextId>/
    ├── upload/<uploaded-file>
    ├── artifact/<remote-agent>/<remote-task-id>/
    │   ├── src/
    │   ├── docs/
    │   └── builds/
    └── log/roles/<remote-agent>.log
```

`A2A_WORKSPACE_ROOT` 是上述逻辑 `workspace/` 的宿主机根目录。所有上下文、
Agent 和 Task 路径都经过安全校验；不得使用 `..`、任意绝对磁盘路径或跨
Workspace 路径。部署时应将容器内 Workspace 持久化挂载到统一的宿主机目录。

## 6. Log API

日志接口与 A2A SSE 分离，不推进 Task 生命周期：

```http
GET /api/log/<contextId>
Accept: application/json
```

成功响应固定为：

```json
{
  "status": "success",
  "data": {"knowledge-extractor": ["完整日志行 1", "完整日志行 2"]}
}
```

读取 `workspace/<contextId>/log/roles/<remote-agent>.log` 的全部行并保持原顺序。
Context 或日志文件不存在时仍返回成功和空数组；读取失败时返回 `status=failed`，
并在 `data` 中提供错误文本。响应不得泄露本地绝对磁盘路径。

## 7. 智能体注册测试

连通性测试可以通过 `agentRegistryConnectivityCheck=true` 请求短确认；服务
不应为测试编写业务分支。没有 Artifact 时，连通性确认也保持
`TASK_STATE_WORKING`；如果 Agent 确实产生业务 Artifact，必须遵守本规范的路径和
`artifactUpdate` 规则。
