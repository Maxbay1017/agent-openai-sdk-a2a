# AI Schedule Remote Agent Server A2A 最小 API 规范

文档状态：A2A 最小目标契约已确认；Remote Agent Server 按本文实现和联调
适用范围：面向 Remote Agent Server 开发人员，规定 A2A HTTP+JSON 请求、Task 生命周期、SSE 事件和 Artifact 语义
协议版本：A2A `1.0`，HTTP+JSON，流式响应使用 SSE；推荐 SDK 版本：`a2a-sdk==1.1.2`；官方文档：https://a2a-protocol.org/latest/`
## 1. Remote Agent Server：流式 A2A endpoint

### 1.1 base URL 和命名约定

本项目约定 `{baseurl}` 表示 Remote Agent 的 HTTP 基础地址：

```text
http://<private-ip>:<port>/<remote-agent-name>
```

其中：

- `<private-ip>:<port>` 是私网 HTTP 服务地址；
- `<remote-agent-name>` 使用注册表中的稳定名称，推荐小写 kebab-case，例如 `knowledge-extractor`；
- 本项目新接入示例不加入 `/a2a`；`<remote-agent-name>` 直接作为 HTTP 路径前缀。

本项目约定的完整流式 endpoint 是：

```text
POST {baseurl}/message:stream
```

示例：

```text
POST http://10.64.106.5:8024/knowledge-extractor/message:stream
```

Remote Agent 的 Agent Card 中，`supportedInterfaces[].url` 应填写完整的 A2A base URL：

```text
http://10.64.106.5:8024/knowledge-extractor
```

### 1.2 Remote Agent Server 最小请求体

Remote Agent Server 接收的 `POST {baseurl}/message:stream` 最小 A2A 请求体如下：

```json
{
  "message": {
    "messageId": "message-a2a-001",
    "contextId": "context-a2a-001",
    "role": "ROLE_USER",
    "parts": [
      {
        "text": "请开始处理代码知识提取任务。"
      },
      {
        "url": "/workspace/task_demo_001/testcase.zip"
      },
      {
        "data": {
          "target_agent": "knowledge-extractor"
        },
        "mediaType": "application/json"
      }
    ]
  },
  "metadata": {
    "aiSchedule": {
      "executionScope": "standalone_remote_delegation",
      "artifactOutputDirectory": "workspace/context-a2a-001/artifact/knowledge-extractor"
    }
  }
}
```

当前最小语义：

- 首次创建 Task 时不发送 `message.taskId`；Remote Agent Server 自行创建 Task，并在响应中返回 Server 分配的 `taskId`。
- Supervisor Layer 接受首次返回的 Server `taskId`；不同 Remote Agent 不要求使用相同的 `taskId`。
- `message.contextId` 必须保持前端传入值；同一个 `contextId` 下允许存在多个 Server 分配的 Task ID。
- 同一个 Remote Agent 的后续继续、观察和取消，必须沿用该 Agent 当前已绑定的 Server `taskId`；不同 Agent、不同 Stage 可以绑定不同的 `taskId`。
- `metadata.aiSchedule.artifactOutputDirectory` 是本项目业务扩展字段，由 Supervisor Layer 生成，表示远端产物保存目录。
- `artifactOutputDirectory` 固定格式为 `workspace/<contextId>/artifact/<remote-agent>`，末尾不加 `/`；它是目录基路径，不在请求阶段拼接尚未知晓的 Remote `taskId`。
- Remote Agent Server 创建 Task 后，将实际产物写入 `<artifactOutputDirectory>/<taskId>/`，并在返回的 Artifact URL 中包含该 Task 子目录。
- 如果有输入文件，Supervisor Layer 将 `task.data.file_dir` 转换为 A2A `parts` 中的 URL Part；该字段不再重复放入 Data Part。
- HTTP 响应使用 `Content-Type: text/event-stream`，每条 SSE `data:` 为一条 A2A 流式事件。



## 2. Workflow 精简 A2A 请求

> Remote Agent Server 应按本节实现 Workflow Stage 请求和 Artifact Handoff。

Workflow 与 Direct 使用相同的 endpoint：

```text
POST {baseurl}/message:stream
```

所有 Workflow Stage Remote Agent 必须使用相同的 `message.contextId`。每个 Remote Agent Server 可在该 Context 下分配自己的 `taskId`；每一次新消息使用新的 `messageId`。

### 2.1 首个 Workflow Stage

首次在某个 Remote Agent Server 上创建 Task 时不发送 `message.taskId`。该 Server 创建并返回自己的 Task ID；不同 Stage Server 的 Task ID 可以不同。

```json
{
  "message": {
    "messageId": "message-workflow-001",
    "contextId": "context-coder-001",
    "role": "ROLE_USER",
    "parts": [
      {
        "text": "执行 analyzer Stage，并返回结构化 Stage Artifact。"
      },
      {
        "url": "/workspace/task_demo_001/testcase.zip"
      },
      {
        "data": {
          "workflow_task": {
            "objective": "完成项目代码分析",
            "task_summary": "扫描项目并形成分析结果",
            "constraints": [],
            "acceptance_criteria": []
          }
        },
        "mediaType": "application/json"
      }
    ]
  },
  "metadata": {
    "aiSchedule": {
      "executionScope": "workflow_stage",
      "workflowStage": "analyzer",
      "stageAttemptId": "workflow-session-001:analyzer:revision-0",
      "artifactOutputDirectory": "workspace/context-coder-001/artifact/analyzer-agent"
    }
  }
}
```

字段职责：


| 字段                        | 用途                                             |
| ------------------------- | ---------------------------------------------- |
| `executionScope`          | 表明本次执行属于 Workflow Stage，而不是 Direct Delegation。 |
| `workflowStage`           | 当前结构化阶段名称，避免 Remote Agent 从自然语言推断。             |
| `stageAttemptId`          | 区分同一 Stage 的首次执行和后续审核修订尝试；用户补充输入仍可沿用当前尝试。      |
| `artifactOutputDirectory` | Supervisor Layer 指定的远端产物持久化目标目录。               |
| `workflow_task`           | 所有 Stage 共享的目标、摘要、约束和验收标准。                     |


`frontendTaskId`、`workflowId`、`workflowSessionId` 和 `workflowTaskId` 都不发送给 Remote Agent Server。A2A Workflow 入口不要求前端 `task_id`；若 Remote Agent 需要额外业务标识，应通过另行约定的 Data Part 字段传递，但不得把它当作 A2A `taskId`。

### 2.2 下游 Stage 的 Artifact Handoff

第一阶段没有上游产物时省略 `input_artifacts`，不发送空数组。下游 Stage 按需在 Data Part 中增加已经验收的上游产物：

```json
{
  "data": {
    "workflow_task": {
      "objective": "完成项目代码分析",
      "task_summary": "扫描项目并形成分析结果",
      "constraints": [],
      "acceptance_criteria": []
    },
    "input_artifacts": [
      {
        "artifact_id": "artifact-analyzer-001",
        "stage": "analyzer",
        "artifact_name": "代码分析结果",
        "artifact_kind": "analysis",
        "artifact_payload": {
          "url": "workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-789/analysis.json"
        }
      }
    ]
  },
  "mediaType": "application/json"
}
```

不再单独发送 `input_artifact_ids`，Remote Agent Server 直接从 `input_artifacts[].artifact_id` 读取。上游 Stage 产物不得重新映射为 `file_dir`。

### 2.3 Workflow 补充与继续状态


| 状态              | `message.taskId` | 新 `messageId` | 请求补充内容                                                             |
| --------------- | ---------------- | ------------- | ------------------------------------------------------------------ |
| 首次 Stage        | 不发送              | 必须            | `workflow_task`；有用户上传文件时增加 URL Part。                               |
| 下游 Stage 首次调用   | 不发送              | 必须            | `workflow_task` 和已验收的 `input_artifacts`。                           |
| 用户补充输入          | 发送当前 Stage 的 Server Task ID      | 必须            | `continuation=user_input`，Text Part 放用户回复。                         |
| Stage Review 接受 | 发送当前 Stage 的 Server Task ID      | 必须            | `continuation=accept` 和被接受的 `candidate_artifact_id`。               |
| Stage Review 修订 | 发送当前 Stage 的 Server Task ID      | 必须            | `continuation=revision`、修订反馈和来源 Artifact ID；使用新的 `stageAttemptId`。 |


用户补充输入、审核接受和审核修订，在当前 Remote Task 尚未进入不可恢复终态时继续使用同一个 Server `taskId`，不改变 `message.contextId`。不同 Stage 的首次调用不携带上一个 Stage 的 `taskId`，而是在同一个 `contextId` 下创建新的 Server Task。若当前 Task 已进入不可恢复终态，允许在相同 `contextId` 下创建替代 Task，并记录其替代关系。

审核修订请求示例：

```json
{
  "message": {
    "messageId": "message-workflow-revision-002",
    "taskId": "remote-analyzer-task-001",
    "contextId": "context-coder-001",
    "role": "ROLE_USER",
    "parts": [
      {
        "text": "请根据审核意见补充。"
      },
      {
        "data": {
          "continuation": "revision",
          "candidate_artifact_id": "artifact-analyzer-001",
          "revision": {
            "feedback": "补充风险分析",
            "source_artifact_id": "artifact-analyzer-001"
          }
        },
        "mediaType": "application/json"
      }
    ]
  },
  "metadata": {
    "aiSchedule": {
      "executionScope": "workflow_stage",
      "workflowStage": "analyzer",
      "stageAttemptId": "workflow-session-001:analyzer:revision-1",
      "artifactOutputDirectory": "workspace/context-coder-001/artifact/analyzer-agent"
    }
  }
}
```

字段含义：


| 字段 | 含义 |
| --- | --- |
| `continuation` | 表示本次请求是对当前 Remote Task 的继续操作；值为 `revision` 时表示要求根据审核意见修订原有 Stage Artifact。 |
| `candidate_artifact_id` | 待审核或待修订的候选产物 ID，用于标识本次审核针对的 Artifact。 |
| `revision` | 修订相关信息对象，包含审核反馈和被修订产物的来源 ID。 |
| `revision.feedback` | 审核方提出的具体修订意见；本例要求补充安全风险分析。 |
| `revision.source_artifact_id` | 被修订产物的来源 Artifact ID，用于建立修订产物与原产物之间的对应关系。 |



### 2.4 Remote Task 响应状态

Remote Agent Server 通过 A2A Task 或 `statusUpdate` 返回状态：


| A2A 状态                      | Supervisor Layer 语义                             |
| --------------------------- | ----------------------------------------------- |
| `TASK_STATE_SUBMITTED`      | Remote Server 已接收 Task，等待执行。                    |
| `TASK_STATE_WORKING`        | Remote Agent 正在执行。                              |
| `TASK_STATE_INPUT_REQUIRED` | Remote Agent 等待用户补充或 Stage Review；后续继续同一个 Task。 |
| `TASK_STATE_COMPLETED`      | Task 已成功完成；正式产物必须通过 A2A Artifact 报告。            |
| `TASK_STATE_FAILED`         | Task 执行失败并进入终态。                                 |
| `TASK_STATE_REJECTED`       | Remote Server 拒绝执行并进入终态。                        |
| `TASK_STATE_CANCELED`       | Task 已取消并进入终态。                                  |
| `TASK_STATE_AUTH_REQUIRED`  | 当前私网 HTTP 阶段不支持，Remote Server 不应返回。             |




### 2.5 文件与产物语义

- `file_dir` 仅表示用户上传的输入文件，不再表示任何产物。
- Supervisor Layer 将非空 `task.data.file_dir` 转换为独立的 A2A URL Part。
- `artifactOutputDirectory` 只表示 Supervisor Layer 指定的产物目录，本身不是产物；固定值不包含 Task ID。
- Remote Agent Server 应将当前 Task 的产物写入 `<artifactOutputDirectory>/<taskId>/`，例如 `workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-789/`。
- 返回的 Artifact URL 应位于当前 Task 子目录下，例如 `workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-789/result.json`。
- 同一 `contextId`、同一 Agent 下存在多个 Task 时，必须使用各自的 `<taskId>` 子目录隔离产物；文件名在该 Task 目录内仍应保持唯一，避免覆盖。
- Remote Agent Server 必须通过 A2A `Artifact` 或 `artifactUpdate` 报告实际产物。
- 下游 Workflow Stage 通过 `input_artifacts` 消费已经验收的上游产物；Handoff 依据 `artifact_id`、Artifact URL 和 Handoff Contract，不依据上下游 Task ID 相等。

目录示例：

```text
workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-789/
workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-890/
workspace/context-coder-001/artifact/designer-agent/task-designer-456/
```

## 3. Direct 与 Workflow 统一 Task Lifecycle SSE 响应

> 实现状态：A2A Client 已能解析这些标准事件，official SDK 契约测试已覆盖标准成功生命周期；Remote Agent Server 需要按本节完成联调。

Direct 与 Workflow 使用完全相同的 A2A wire response。差异只存在于 Supervisor Layer 的业务消费方式：


| 场景       | Artifact 的业务含义                | 特有行为                                                                              |
| -------- | ----------------------------- | --------------------------------------------------------------------------------- |
| Direct   | 最终输出                          | 通常在 Artifact 完成后进入 `TASK_STATE_COMPLETED`。                                        |
| Workflow | 当前 Stage 的 Artifact Candidate | 需要审核时进入 `TASK_STATE_INPUT_REQUIRED`，并声明 `inputPurpose=stage_review`；审核通过后才能完成或交接。 |


新接入的 A2A Remote Agent Server 统一返回 Task lifecycle，不使用 Message-only response。现有 Client 可以继续保留 Message-only 兼容能力，但它不属于本规范的新接入基线。

### 3.1 SSE framing

响应头：

```http
HTTP/1.1 200 OK
Content-Type: text/event-stream
```

每个事件必须使用：

```text
data: <一个完整的 StreamResponse JSON>

```

每个 `StreamResponse` 只能包含 `task`、`statusUpdate` 或 `artifactUpdate` 中的一项。初次创建 Task 时，第一帧返回 Task snapshot；继续已有 Task 时，可以直接从 `statusUpdate` 开始。

### 3.2 统一成功响应

```json
  {
    "task": {
      "id": "task-001",
      "contextId": "context-001",
      "status": {
        "state": "TASK_STATE_SUBMITTED"
      }
    }
  }
```

```json
  {
    "statusUpdate": {
      "taskId": "task-001",
      "contextId": "context-001",
      "status": {
        "state": "TASK_STATE_WORKING",
        "message": {
          "messageId": "message-progress-001",
          "role": "ROLE_AGENT",
          "parts": [
            {
              "text": "正在处理任务"
            }
          ]
        }
      }
    }
  }
```

```json
  {
    "artifactUpdate": {
      "taskId": "task-001",
      "contextId": "context-001",
      "artifact": {
        "artifactId": "artifact-001",
        "parts": [
          {
            "url": "workspace/context-001/artifact/knowledge-extractor/task-001/result.json",
            "mediaType": "application/json"
          }
        ]
      },
      "append": false,
      "lastChunk": true
    }
  }
```

```json
  {
    "statusUpdate": {
      "taskId": "task-001",
      "contextId": "context-001",
      "status": {
        "state": "TASK_STATE_COMPLETED",
        "message": {
          "messageId": "message-completed-001",
          "role": "ROLE_AGENT",
          "parts": [
            {
              "text": "任务处理完成"
            }
          ]
        }
      }
    }
  }

```

真实 SSE 响应会将每个数组元素单独包装为一帧：`data: <JSON>`。

同一个 Remote Task 生命周期内，`Task.id`、该 Task 的所有事件 `taskId` 和 `contextId` 必须保持一致。整个 `contextId` 可以包含多个不同的 Task ID；不同 Stage 或不同 Remote Agent 不要求共享同一个 `taskId`。

示例：

```text
contextId = context-coder-001
├── analyzer-agent  -> task-analyzer-001
├── designer-agent  -> task-designer-001
└── generator-agent -> task-generator-001
```

这里的三个 `taskId` 都由对应的 Remote Agent Server 创建；它们通过相同的 `contextId` 归属于同一会话，但分别维护各自的 Task 生命周期。

### 3.3 StatusUpdate 与 `status.message`

没有需要展示的内容时，状态帧可以保持最小形式：

```json
{
  "statusUpdate": {
    "taskId": "task-001",
    "contextId": "context-001",
    "status": {
      "state": "TASK_STATE_WORKING"
    }
  }
}
```

需要返回进度、提问、失败原因或完成摘要时，增加 `status.message`：

```json
{
  "statusUpdate": {
    "taskId": "task-001",
    "contextId": "context-001",
    "status": {
      "state": "TASK_STATE_WORKING",
      "message": {
        "messageId": "message-progress-001",
        "role": "ROLE_AGENT",
        "parts": [
          {
            "text": "正在扫描代码并生成知识提取结果"
          }
        ]
      }
    }
  }
}
```

规则：

- `status.message.messageId` 是 Server 生成的新消息 ID，不复用 Client 请求的 `messageId`；
- `status.message` 不重复携带 `taskId`、`contextId`；前端以外层 `statusUpdate.taskId`、`statusUpdate.contextId` 作为唯一关联字段；
- `status.message.role` 必须是 `ROLE_AGENT`；
- `status.message` 只用于状态说明，不得替代正式 Artifact；
- 普通 `WORKING`、`COMPLETED` 状态不强制携带 `status.message`；`INPUT_REQUIRED` 必须携带提问或审核提示，例如：
  ```json
  {
    "statusUpdate": {
      "taskId": "task-001",
      "contextId": "context-001",
      "status": {
        "state": "TASK_STATE_INPUT_REQUIRED",
        "message": {
          "messageId": "message-input-001",
          "role": "ROLE_AGENT",
          "parts": [
            {
              "text": "请提供需要分析的模块范围"
            }
          ]
        }
      }
    }
  }
  ```



### 3.4 ArtifactUpdate 与分片字段

不分片的最小 Artifact 响应：

```json
{
  "artifactUpdate": {
    "taskId": "task-001",
    "contextId": "context-001",
    "artifact": {
      "artifactId": "artifact-001",
      "parts": [
        {
          "url": "workspace/context-001/artifact/knowledge-extractor/task-001/result.json",
          "mediaType": "application/json"
        }
      ]
    },
    "append": false,
    "lastChunk": true
  }
}
```

`append` 的用途：

- `false`：当前事件是这个 `artifactId` 的首个内容块，不追加到已有内容；
- `true`：把当前 `parts` 追加到同一个 `artifactId` 已经收到的内容之后；
- 尚未收到首块时不得直接发送 `append=true`。

`lastChunk` 的用途：

- `false`：Artifact 尚未发送完整，Server 后续还会发送同一个 `artifactId` 的分片；
- `true`：当前事件是最后一个分片，Artifact 已 sealed；此后不得继续追加或覆盖该 `artifactId`。

合法组合：


| 场景                  | `append` | `lastChunk` |
| ------------------- | -------- | ----------- |
| 不分片，一次发送完整 Artifact | `false`  | `true`      |
| 分片首块                | `false`  | `false`     |
| 分片中间块               | `true`   | `false`     |
| 分片末块                | `true`   | `true`      |


`lastChunk=true` 时必须至少包含一个 Part。修订产物必须使用新的 `artifactId`，不得通过 `append=false` 覆盖已经 sealed 的旧 Artifact。

### 3.5 Input Required

Direct 和 Workflow 使用相同的 `TASK_STATE_INPUT_REQUIRED` 响应结构，只通过 `inputPurpose` 区分原因：

```json
{
  "statusUpdate": {
    "taskId": "task-001",
    "contextId": "context-001",
    "status": {
      "state": "TASK_STATE_INPUT_REQUIRED",
        "message": {
          "messageId": "message-input-001",
          "role": "ROLE_AGENT",
        "parts": [
          {
            "text": "请提供需要分析的模块范围"
          }
        ]
      }
    },
    "metadata": {
      "aiSchedule": {
        "inputPurpose": "user_input"
      }
    }
  }
}
```

`inputPurpose` 只允许：

- `user_input`：Direct 或 Workflow Remote Agent 需要用户补充业务输入；
- `stage_review`：Workflow Remote Agent 已报告 Stage Artifact，等待 Supervisor Layer 接受或要求修订。

Workflow Stage Review 的完整响应示例如下。Remote Agent Server 先通过
`artifactUpdate` 报告一个已封存的 Stage Artifact，再通过
`TASK_STATE_INPUT_REQUIRED` 暂停当前 Task，等待 Supervisor Layer 接受或要求修订：

```json
{
  "artifactUpdate": {
    "taskId": "task-analyzer-001",
    "contextId": "context-coder-001",
    "artifact": {
      "artifactId": "artifact-analyzer-001",
      "name": "analyzer-stage-candidate",
      "parts": [
        {
          "url": "workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-001/analysis.json",
          "mediaType": "application/json"
        }
      ]
    },
    "append": false,
    "lastChunk": true
  }
}
```

```json
{
  "statusUpdate": {
    "taskId": "task-analyzer-001",
    "contextId": "context-coder-001",
    "status": {
      "state": "TASK_STATE_INPUT_REQUIRED",
      "message": {
        "messageId": "message-stage-review-001",
        "role": "ROLE_AGENT",
        "parts": [
          {
            "text": "analyzer Stage Artifact 已生成，请审核！。"
          }
        ]
      }
    },
    "metadata": {
      "aiSchedule": {
        "inputPurpose": "stage_review"
      }
    }
  }
}
```

该场景的约束：

- `artifactUpdate.lastChunk=true` 表示当前 Stage Artifact 已封存，可以进入审核；
- `TASK_STATE_INPUT_REQUIRED` 是可继续状态，不是 Task 终态；
- Supervisor Layer 接受或要求修订时，在当前 Task 尚未进入不可恢复终态时继续复用相同的 Server `taskId` 和 `contextId`，只生成新的 `messageId`；
- 不同 Stage 首次调用可以在相同 `contextId` 下使用不同的 Server `taskId`；Stage 之间不要求 `taskId` 相等；
- 当前 Task 进入不可恢复终态后，允许在相同 `contextId` 下创建替代 Task，并在 Runtime 中记录 `supersedes_remote_task_id`；
- 在 Stage Review 完成前，不应发送 `TASK_STATE_COMPLETED`；
- 修订后的产物必须使用新的 `artifactId`，并在 Artifact metadata 中通过 `supersedesArtifactId` 指向被修订的产物。

`INPUT_REQUIRED` 是可继续状态，不是终态。后续请求复用当前 Remote Task 的 `message.taskId` 和相同的 `message.contextId`，并使用新的 `messageId`。如果是下一个 Stage 的首次调用，则不携带上一个 Stage 的 `taskId`，由新的 Remote Agent Server 创建新的 Task。

### 3.6 Revision lineage

审核修订必须创建新的 Artifact，并只增加一个必要的 lineage 扩展字段：

```json
{
  "artifactUpdate": {
    "taskId": "task-001",
    "contextId": "context-001",
    "artifact": {
      "artifactId": "artifact-002",
      "metadata": {
        "aiSchedule": {
          "supersedesArtifactId": "artifact-001"
        }
      },
      "parts": [
        {
          "url": "workspace/context-001/artifact/analyzer-agent/task-001/result-v2.json",
          "mediaType": "application/json"
        }
      ]
    },
    "append": false,
    "lastChunk": true
  }
}
```

### 3.7 思考内容（Reasoning）标记

Agent 的思考/推理过程（chain-of-thought，简称 CoT）与面向用户的正文一样，
通过 `status.message` 或独立 `message` 下发；两者用消息级标记区分。

#### 3.7.1 标记位置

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

独立 `message` 事件使用相同的写法（`message.metadata.aiSchedule.messageKind`）。

#### 3.7.2 语义与要求

- `messageKind: "reasoning"` 表示该消息内容是 Agent 的思考过程，不是
  面向用户的正文；缺省（不携带）表示普通消息。
- 思考消息与普通消息遵守相同的 `messageId`、`taskId`、`contextId`
  规则；同一条思考消息的所有相关帧标记保持一致。
- Supervisor Layer 收到该标记后，归一化为前端 SSE `message` 帧的
  `thinking: true` 字段；前端以可折叠"思考"面板展示，不作为普通正文。

## 4. Workspace Schema

> Workspace 是 Remote Agent Server 保存输入文件引用、产物和运行日志的统一目录。

本项目以 A2A `contextId` 作为 Workspace 根目录，而不是以单个 Task ID 作为根目录。
同一个 `contextId` 下可以存在多个 Remote Task，因此 Remote Agent Server 必须按
Agent 和 Server Task ID 对产物进行隔离。

### 4.1 目录约定

```text
workspace/
└── <contextId>/
    ├── upload/
    │   └── <uploaded-file>
    ├── artifact/
    │   └── <remote-agent>/
    │       └── <remote-task-id>/
    │           ├── src/
    │           ├── docs/
    │           └── builds/
    └── log/
        └── roles/
            └── <remote-agent>.log
```

目录语义：

- `workspace/<contextId>/upload/`：用户上传文件的共享存储位置。前端的
  `task.data.file_dir` 会被转换为 A2A `message.parts[].url`，Remote Agent Server
  按约定读取该 URL，不应将其误认为产物目录。
- `workspace/<contextId>/artifact/<remote-agent>/`：该 Remote Agent 的产物根目录，
  对应请求 metadata 中的 `artifactOutputDirectory`。
- `workspace/<contextId>/artifact/<remote-agent>/<remote-task-id>/`：当前 Server Task
  的实际产物目录，用于隔离同一 Context 下的多个 Task。内部 `src/`、`docs/`、
  `builds/` 等子目录由 Remote Agent Server 根据业务需要决定。
- `workspace/<contextId>/log/roles/<remote-agent>.log`：该 Agent 在当前 Context 下的
  运行日志。日志应采用追加写入，不能覆盖同一 Context 下已有 Task 的日志。

部署注意事项：

- 每个 Remote Agent Server 部署时，必须通过 Docker volume 将其容器内使用的
  `workspace` 目录挂载到服务器宿主机的
  `/home/sj_0510/file_server/data/workspace`，确保输入文件、产物和日志使用统一的持久化存储。
- Remote Agent Server 在容器内应使用挂载后的 `workspace` 目录读写文件，不应将文件仅保存
  在容器临时文件系统中；容器重启或重新部署后仍必须能够访问已有的 Workspace 数据。
### 4.2 artifactOutputDirectory 规则

Supervisor Layer 在 A2A 请求的 metadata 中发送：

```json
{
  "metadata": {
    "aiSchedule": {
      "artifactOutputDirectory": "workspace/<contextId>/artifact/<remote-agent>"
    }
  }
}
```

Remote Agent Server 必须：

1. 使用该目录作为产物根目录，不自行切换到其他 Workspace 根目录；
2. 在其下创建当前 Server `taskId` 子目录；
3. 将正式产物写入该 Task 目录，并通过 A2A `Artifact`/`artifactUpdate` 返回 URL Part；
4. 不把 `artifactOutputDirectory` 再重复放入 `message.parts[].data`；
5. 不把日志文件当作正式 Artifact 返回，除非该日志本身是用户要求的业务产物。

产物 URL 示例：

```json
{
  "url": "workspace/context-coder-001/artifact/analyzer-agent/task-analyzer-789/analysis.json",
  "mediaType": "application/json"
}
```

`contextId`、Remote Agent 名称和 Server `taskId` 应按原值或注册规范化值拼接，禁止使用
未校验的 `..`、绝对磁盘路径或跨 Workspace 路径。Remote Agent Server 可以自行决定
Task 目录内部的文件名和子目录，但不得改变上述 Workspace 顶层结构。

## 5. Log API

> Log API 用于后端轮询 Remote Agent 的完整运行日志；它与 A2A 调度接口
> `/message:stream` 分离，不使用 SSE，也不参与 Task 生命周期推进。

### 5.1 接口约定

Remote Agent Server 应提供独立的日志查询接口：

```http
GET http://<private-ip>:<port>/api/log/<contextId>
Accept: application/json
```

示例：

```http
GET http://10.64.106.5:8024/api/log/<contextId>
```

日志接口使用 Remote Agent Server 的 HTTP 主机和端口，但路径固定为 `/api/log/<contextId>`，
不追加 Remote Agent 名称，也不使用查询参数传递 `contextId`。例如 A2A 调度接口为：

```text
http://10.64.106.5:8024/knowledge-extractor
```

对应日志接口为：

```text
http://10.64.106.5:8024/api/log/context-a2a-001
```

后端负责按需轮询该接口；前端不直接访问 Remote Agent Server 的
Log API，也不通过 `/api/schedule/stream` 获取日志。

### 5.2 日志文件与读取规则

Remote Agent Server 可以将日志写入：

```text
workspace/<contextId>/log/roles/<remote-agent>.log
```

请求日志时直接读取该文件，将每一行按原顺序放入对应 Agent 名称的数组中，并进行
全量返回。日志接口不改变 Workspace 目录结构，不返回日志文件的本地磁盘绝对路径。

如果请求的 `contextId` 不存在或日志文件尚未创建，Remote Agent Server 应返回成功状态
和空数组，而不是将“无日志”视为 A2A Task 失败：

```json
{
  "status": "success",
  "data": {
    "knowledge-extractor": []
  }
}
```

### 5.3 响应格式

响应顶层结构固定为：

```json
{
  "status": "success",
  "data": {
    "<remote-agent>": [
      "<完整日志行 1>",
      "<完整日志行 2>"
    ]
  }
}
```

`status` 只允许 `success` 或 `failed`。成功时 `data` 是 Agent 名称到日志行数组的
映射；失败时仍建议返回 `data`，并在其中提供错误信息：

```json
{
  "status": "failed",
  "data": {
    "knowledge-extractor": [
      "日志读取失败：文件暂不可用"
    ]
  }
}
```

### 5.4 完整 mock 响应示例

以下数据仅用于联调和文档示例，不代表真实业务日志：

```json
{
  "status": "success",
  "data": {
    "designer": [
      "[DESIGN] [2026-08-05 10:01:12] [INFO] [轮次] 1 / 3：开始生成模块设计文档",
      "[DESIGN] [2026-08-05 10:01:18] [DEBUG] 已完成模块边界和组件依赖分析",
      "[DESIGN] [2026-08-05 10:01:25] [INFO] [轮次] 1 / 3：模块设计文档生成成功"
    ],
    "coder": [
      "[CODING] [2026-08-05 10:02:03] [INFO] 开始分析目标模块的函数依赖",
      "[CODING] [2026-08-05 10:02:11] [DEBUG] 已识别 12 个函数和 4 个组件",
      "[CODING] [2026-08-05 10:02:20] [INFO] 代码知识提取结果已写入 Artifact 目录"
    ]
  }
}
```

日志内容属于 Remote Agent Server 的运行观测数据，不应替代 A2A `Artifact`。正式业务
产物仍必须通过 A2A `artifactUpdate` 返回；日志接口只返回文本日志，不改变
`Task`、`Artifact` 或 `contextId` 的生命周期语义。

## 6. 智能体注册

总而言之，智能体不应为各种测试编写相应的处理分支或者处理逻辑，应把所有输入当作正常业务输入，自行识别与判断，并给出相应的响应。只有在特殊情况下，才可考虑通过标识符识别测试场景并进入特定处理分支或逻辑。

### 6.1 连通性测试

连通性测试用于测试接入智能体的端点是否可达，响应是否正常返回并合法，不涉及智能体的具体业务，目的是在进行业务测试前，也就是可用性测试前，保证智能体是连通的。

理论上，接入智能体需要根据 `parts.text` 自行识别与判断，并做出响应。如果智能体不具备相应功能，可通过 `agentRegistryConnectivityCheck` 判断是否处于连通性测试，进而直接返回一个响应，短期内可行，不建议长期。

```json
{
  "message": {
    "messageId": "<generated-probe-id>",
    "contextId": "<generated-connectivity-context-id>",
    "role": "ROLE_USER",
    "parts": [
      {
        "text": "A2A connectivity check only. Reply with a short acknowledgement. Do not call tools, access files or networks, change state, or perform any other action."
      }
    ]
  },
  "metadata": {
    "probeId": "<generated-probe-id>",
    "agentRegistryConnectivityCheck": true,
    "contractVersion": "4"
  }
}
```

### 6.2 可用性测试

可用性测试用于测试接入智能体的业务是否正常执行，响应是否合法，产物路径是否符合以及是否真实存在，目的是在真正接入系统前，排查智能体可能存在的接入问题，保证智能体的业务是可行的。

理论上，接入智能体应当把此次调用当做一次正常的真实的业务调用，并做出响应。如果智能体不想进行可用性测试，可通过 `agentRegistryAvailabilityTest` 判断是否处于可用性测试，进而直接返回一个响应。目前采用自动审核加人工审核，所以前端可以通过人工审核进行放行，短期内可行，不建议长期。

```json
{
  "message": {
    "messageId": "<generated-availability-run-id>",
    "contextId": "<generated-availability-context-id>",
    "role": "ROLE_USER",
    "parts": [
      {
        "text": "请开发一个命令执行的工具"
      },
      {
        "data": {}
      }
    ]
  },
  "metadata": {
    "artifactOutputDirectory": "workspace/<generated-availability-context-id>/artifact/analyzer-agent",
    "aiSchedule": {
      "artifactOutputDirectory": "workspace/<generated-availability-context-id>/artifact/analyzer-agent"
    },
    "agentRegistryAvailabilityTest": true,
    "runId": "<generated-availability-run-id>",
    "contractVersion": "9"
  }
}
```
