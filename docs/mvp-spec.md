# MVP 规格

## 数据层

### MemoryItem

必填字段为 `id`、`namespace`、`kind`、`text`、`source`、`status`、`createdAt` 和 `updatedAt`。

`namespace` 表示数据归属。`scope` 表示调用方可以看到的范围。两者分开保存，便于后续支持共享项目记忆和只读公开记忆。

### 状态

```text
candidate -> active -> superseded
candidate -> rejected
active -> forgotten
active -> expired
```

删除使用 tombstone 表示。物理清理属于后续维护任务。

## 操作

### propose

输入记忆文本、类型、来源、namespace、scope 和调用方允许范围。返回候选 ID，不改变长期上下文。

### commit

确认候选记忆并写入索引。提交时校验权限、长度、来源和冲突关系。

### search

输入查询、调用方身份、namespace、scope、时间约束和 `topK`。返回命中记忆、来源、分数、检索状态和 trace ID。调用方范围必须在服务端执行过滤。

### get

按记忆 ID 读取完整条目。调用方必须通过范围检查。

### forget

按 ID、来源或用户确认的精确内容创建 tombstone。默认搜索立即排除该条目。

### export

导出带 schema 版本的 JSONL，包含有效条目、tombstone 和来源关系。

### rebuild

从事实存储重建 SAG2 索引，并执行条目数量、状态和内容摘要校验。

## CLI 草案

```powershell
dsh-sag2-memory propose --namespace project:dafeiyu --kind fact --text "..." --scope project:dafeiyu --allow-scope project:dafeiyu
dsh-sag2-memory commit mem_01 --allow-scope project:dafeiyu --admin
dsh-sag2-memory search --namespace project:dafeiyu --query "上次为什么这样设计" --allow-scope project:dafeiyu
dsh-sag2-memory forget --id mem_01 --allow-scope project:dafeiyu --admin
dsh-sag2-memory export --output memory.jsonl --allow-scope project:dafeiyu --admin
dsh-sag2-memory rebuild --admin
```

## 大肥鱼接入规则

- `记住` 调用 `propose` 或已确认的提交流程。
- 工具和任务结果调用 `propose`。
- `忘记` 调用 `forget`。
- 普通成员只使用公开 namespace。
- 管理员记忆只在 owner namespace 中检索。
- 模型上下文只注入检索结果和来源，不注入整个记忆库。
- 记忆服务不可用时，秘书核心保留明确的降级状态。
