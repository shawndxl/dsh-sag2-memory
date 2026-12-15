# MCP 与 CLI 接口

## MCP 工具

服务在启动时固定授权范围、管理员模式和可选的 `owner`。宿主在 `tools/list` 中读取实际参数要求，使用 `tools/call` 调用。成功结果在 `result.structuredContent` 中，同时提供 JSON 文本。[MCP 启动与配置](mcp.md)

| 工具 | 可用模式 | 参数和结果 |
| --- | --- | --- |
| `memory_search` | 普通、管理员 | 传入 `query`，可选 `namespace`、`branch`、`topK`，返回当前有效的可见命中 |
| `memory_propose` | 普通、管理员 | 传入 `kind`、`text`、`source`，无默认 namespace 时还须传入 `namespace`，返回候选条目 |
| `memory_get` | 普通、管理员 | 传入 `memoryId`，普通服务只返回当前有效的活动记忆，管理员可查看其他状态 |
| `memory_commit` | 管理员 | 传入 `memoryId` 和可选 `supersedes`，返回已提交条目 |
| `memory_forget` | 管理员 | 传入 `memoryId` 和可选 `reason`，返回已标记为 `forgotten` 的条目 |
| `memory_rebuild` | 管理员 | 无参数，重建全库 SQLite 搜索索引，返回 `indexed` 和 `skipped` |

`memory_propose` 的 `source.type` 支持 `user`、`task`、`tool`、`wiki`、`import` 和 `session`。服务设置 `source.verified=false`，仅采纳宿主配置的 `source.owner`。可选参数包括 `scope`、`branch`、`confidence` 和 `expiresAt`。共享范围默认仅含当前 namespace，写权限须覆盖 namespace 和所有共享范围。

## 搜索结果

`memory_search` 的 `topK` 默认为 8，取值 1–100。以下示例是 `tools/call` 的 `params`。

```json
{
  "name": "memory_search",
  "arguments": {
    "query": "SQLite",
    "namespace": "project:example",
    "topK": 5
  }
}
```

结果顶层包含 `query`、`hits`、`retrievalStatus`、`traceId` 和 `trace`。每条命中包含 `memId`、`text`、`score`、`matchedBy`、`source`、`namespace`、`scope`、`validity`、`kind` 和 `status`。

| `retrievalStatus` | 本次检索路径 |
| --- | --- |
| `bm25` | SQLite FTS5/BM25 命中 |
| `fallback` | 本地关键词匹配，也可能返回空列表 |
| `sag2-bm25` | SAG2 快照与本地词法评分 |
| `sag2-jev` | SAG2 启用外部 JEV 评分 |
| `sag2-degraded` | JEV 超时或评分失败，改用 SAG2 本地评分 |

快照缺失、与当前授权视图不符或不可用时，服务使用 SQLite，并在 `trace.sag2Fallback` 记录 `missing`、`stale` 或 `unavailable`。SAG2 结果的 `trace.jevAttempts` 与 `trace.jevUsage` 提供调用信息，降级时 `trace.jevError` 给出 `timeout` 或 `scoring_failed`。

## 错误处理

MCP 使用 JSON-RPC 错误。解析失败为 `-32700`，无效请求为 `-32600`，未知方法为 `-32601`，工具参数格式错误为 `-32602`，存储异常为 `-32603`。权限不足、条目不可见或不存在、状态冲突等工具执行错误为 `-32000`。

本地 CLI 将执行错误以 `{"error":"…"}` 写入标准错误流并返回退出码 2。批量导入、JSON 导出与 SAG2 快照构建使用本地 CLI。[操作与示例](mvp-spec.md)
