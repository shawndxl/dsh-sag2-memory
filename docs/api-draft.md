# MCP 与 CLI 接口草案

## MCP 工具

当前实现采用启动时固定的服务 scope。普通服务只列出搜索、候选和读取工具，管理员服务额外列出提交、遗忘和重建工具。下面的 `scope`、`includeTrace` 和 `memory_explain` 属于后续协议草案，目前不能直接调用。

### memory_search

```json
{
  "query": "上次项目为什么采用本地控制面",
  "namespace": "project:dafeiyu",
  "topK": 8
}
```

返回结果需要包含 `memId`、`text`、`score`、`source`、`scope`、`validity` 和 `retrievalStatus`。

### memory_propose

创建候选记忆。来源类型包括 `user`、`task`、`tool`、`wiki` 和 `import`。

### memory_commit

提交候选记忆。调用方需要拥有对应 namespace 的写权限，提交 supersedes 时还需要拥有旧记忆的范围。

### memory_forget

创建删除 tombstone，并返回删除操作的审计 ID。

### memory_explain（后续版本）

返回命中记忆的来源、候选阶段、SAG2 评分状态和过滤原因。当前版本请使用 `memory_search` 返回的 `traceId` 和 `trace` 字段。

## 错误状态

```text
memory.scope_denied
memory.not_found
memory.expired
memory.forgotten
memory.conflict
memory.judge_unavailable
memory.degraded
memory.rebuild_required
```

`memory.degraded` 表示检索完成，但未使用配置中的完整 SAG2 判别流程。调用方可以继续展示结果，也可以要求宿主确认是否接受降级结果。
