# MVP 规格

## 数据与权限

[MemoryItem v1](../schema/memory-item.schema.json) 必填字段为 `schemaVersion`、`id`、`namespace`、`kind`、`text`、`source`、`status`、`createdAt` 和 `updatedAt`。正文上限为 20,000 个字符，时间戳须包含时区。

- `namespace` 指定归属分区。每条记忆的 `scope` 列出共享范围，写入时至少包含一项，默认值为当前条目的 `[namespace]`。
- 宿主为每个调用方配置授权范围。读取时，授权范围须包含条目的 namespace 或与条目的 scope 有交集。写入、提交和遗忘均要求授权覆盖 namespace 和全部共享范围。
- `source.owner` 记录宿主指定的主体，访问权限由授权范围决定。需要用户隔离时，为各用户分别分配授权范围。
- 搜索指定 `branch` 时匹配同分支及未指定分支的条目，省略时搜索所有可见分支。

## 写入与读取

1. `propose` 保存候选并返回 ID。检索和普通 `get` 仅返回当前有效的 `active` 记忆。管理员可用 `get --admin` 审核候选。
2. 管理员用 `commit` 激活候选。传入 `--supersedes` 时，旧条目须为同一 namespace 下可写的活动记忆，提交后转为 `superseded`。
3. `search` 返回原文、来源、分数、有效期和检索轨迹。到达 `validUntil` 或 `expiresAt` 的活动记忆转为 `expired`，早于 `validFrom` 的记忆暂不参与检索。
4. 管理员用 `forget --id` 或 `forget --text` 标记 `forgotten` 并记录墓碑和审计。精确文本匹配支持 `--namespace` 限定，批量遗忘会先校验所有命中的写权限。原文保留在本地库，后续搜索及索引重建排除已遗忘条目。

## 导出与迁移

`export --admin` 按读取权限导出一个 UTF-8 JSON 对象，包含 `format: "dsh-sag2-memory-export"`、`schemaVersion: 1`、`items`、`tombstones` 和 `audit`。默认包含候选等可见条目，添加 `--include-forgotten` 才包含已遗忘原文及其墓碑。

`import` 接受该导出包、普通 JSON 对象或数组、JSONL、Markdown 列表和段落。它也识别 Mem0 的 `memory` 字段以及 MCP server-memory 的实体观察记录，跳过实体关系。

- 先用 `--dry-run` 查看计划导入数、重复数和样例。预览以只读方式检查已有数据库，首次使用时可直接在内存中预览。
- 记录自带的 namespace 优先于环境默认值。显式 `--namespace` 和 `--scope` 分别重设整批的归属和共享范围。任一待写条目校验或授权失败，整批候选及审计一起回滚。
- 默认跳过已过期、已拒绝及已被替换的条目，可用 `--include-inactive` 纳入这些记录。已遗忘或带对应墓碑的记录始终跳过。
- 批内及重试时按内容、范围和来源等字段去重，包括目标库里已遗忘的相同记录。ID 冲突的不同记忆另分配 ID。
- 导入创建 `candidate` 并记录新的审计，保留原始 ID 到 `source.originalId`，设置 `source.type=import` 和 `source.verified=false`。调用方审核后逐条提交。

## 索引与离线检索

SQLite 保存事实和生命周期。默认检索使用 FTS5/BM25，FTS5 不可用或缺少可见命中时改用本地关键词匹配。`rebuild --admin` 重建全库 FTS5 索引。

安装可选 SAG2 后，`rebuild --admin --sag2-index snapshot.sqlite` 按授权范围及可选 namespace、branch 构建独立快照。检索时用相同范围和筛选条件指定 `--sag2-index`。当前可见条目与快照摘要不一致时，服务回退到 SQLite，管理员可重新构建快照。JEV 由 Python 宿主显式提供评分客户端。[检索状态与错误处理](api-draft.md)

## CLI 示例

安装后在空目录运行以下 PowerShell 示例，两个 SQLite 文件分别模拟源库和目标库。

```powershell
$env:DSH_SAG2_MEMORY_SCOPES = "project:example"
$env:DSH_SAG2_MEMORY_NAMESPACE = "project:example"
$item = dsh-sag2-memory --db source.sqlite propose --text "Use SQLite for local storage" | ConvertFrom-Json
dsh-sag2-memory --db source.sqlite commit $item.id --admin
dsh-sag2-memory --db source.sqlite search --query SQLite
dsh-sag2-memory --db source.sqlite export --output memory.json --admin
dsh-sag2-memory --db target.sqlite import --input memory.json --dry-run
dsh-sag2-memory --db target.sqlite import --input memory.json
```
