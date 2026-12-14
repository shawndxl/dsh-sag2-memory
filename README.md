# dsh-sag2-memory

源码仓库位于 [github.com/shawndxl/dsh-sag2-memory](https://github.com/shawndxl/dsh-sag2-memory)。

`dsh-sag2-memory` 是面向 DeepSeek Harness 生态的本地长期记忆服务。它使用 SAG2 作为证据检索层，为 DSH、桌面 Agent 和大肥鱼提供带来源、范围和生命周期的记忆查询。

项目目标是让记忆可以被检索、解释、迁移和删除。记忆写入遵循候选、确认、提交的流程，外部动作仍由调用方自己的权限和任务控制面负责。

## 当前阶段

项目已完成 M0 数据契约和 M1 本地存储检索的第一轮实现。当前交付物包括：

- [项目章程](docs/project-charter.md)
- [MVP 规格](docs/mvp-spec.md)
- [MCP 与 CLI 接口草案](docs/api-draft.md)
- [MemoryItem JSON Schema](schema/memory-item.schema.json)
- SQLite 存储、候选提交、遗忘、过期和 supersedes
- FTS5/BM25 检索和无索引时的关键词降级
- CLI、MCP stdio 服务与离线单元测试

## MVP 目标

- SQLite 记忆存储与 SAG2 检索索引
- 用户、Agent、项目和 Git 分支范围隔离
- `propose`、`commit`、`search`、`get`、`forget`、`export`、`rebuild` 操作
- 来源、有效期、冲突和 supersedes 关系
- CLI 与 MCP 服务
- BM25 离线降级和 JEV `degraded` 状态
- 最小离线评测和跨范围泄漏测试

## 本地运行

需要 Python 3.11 或更高版本。开发阶段可以直接从源码运行：

```powershell
cd dsh-sag2-memory
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m dsh_sag2_memory --db data/memory.sqlite init
```

基本流程如下：

```powershell
$item = python -m dsh_sag2_memory --db data/memory.sqlite propose `
  --namespace project:dafeiyu --kind fact `
  --text "External writes require admin confirmation" `
  --scope project:dafeiyu --allow-scope project:dafeiyu | ConvertFrom-Json

python -m dsh_sag2_memory --db data/memory.sqlite commit $item.id `
  --allow-scope project:dafeiyu --admin
python -m dsh_sag2_memory --db data/memory.sqlite search `
  --query "external writes" --allow-scope project:dafeiyu
python -m dsh_sag2_memory --db data/memory.sqlite forget --id $item.id `
  --allow-scope project:dafeiyu --admin
```

MCP 服务把 scope 固定在进程启动参数中，调用方不能通过工具参数伪造身份。普通服务列出并提供 `memory_search`、`memory_propose` 和 `memory_get`。提交、遗忘和重建需要管理员服务或本地 CLI。管理员 MCP 服务需要显式添加 `--admin`。

## 发布前检查

在发布插件前执行下面的检查，确认 Python 测试、Node 入口和 npm 包清单都通过：

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
node --check index.js
npm pack --dry-run
```

Harness 安装后，插件详情页中的组件应显示为“运行中”。数据库建议放在用户可写目录，并通过 `DSH_SAG2_MEMORY_DB` 指定路径。不要把真实会话数据或 `data/` 下的 SQLite 文件提交到仓库。

Node 适配层每次调用使用独立的本地 Python 请求进程，默认超时 30 秒。可以通过 `DSH_SAG2_MEMORY_TIMEOUT_MS` 调整，允许范围是 1 秒到 5 分钟。

核心服务默认使用 SQLite FTS5 和 BM25。可选 SAG2 快照适配器已经接入，JEV 外部证据评分仍需显式配置，未配置时状态为 `sag2-bm25`。

可选安装 `pip install -e ".[sag2]"` 后，可以使用 `dsh_sag2_memory.sag2_engine.Sag2Engine` 为固定授权 scope 建立 SAG2 快照索引。快照在记忆提交、遗忘、过期或 scope 变化后需要管理员显式重建。未配置 JEV 时适配器使用 SAG2 本地词法评分，配置 JEV 客户端后才会启用外部证据评分。

## MCP 服务

安装包后可以用固定的服务器 scope 启动 MCP stdio 服务：

```powershell
python -m dsh_sag2_memory.mcp_server `
  --db data/memory.sqlite --scope project:dafeiyu
```

管理员服务示例：

```powershell
python -m dsh_sag2_memory.mcp_server `
  --db data/memory.sqlite --scope project:dafeiyu --admin
```

普通服务列出并提供 `memory_search`、`memory_propose` 和 `memory_get`。管理员服务额外提供 `memory_commit`、`memory_forget` 和 `memory_rebuild`。Node 适配层默认使用 `project:dafeiyu`，管理员范围通过 `DSH_SAG2_MEMORY_ADMIN_SCOPES` 显式配置。

## 设计边界

该服务负责记忆数据、检索、生命周期和审计信息。人格设定、对话编排、外部写操作授权和任务执行由宿主应用负责。

## 参考实现

- [SAG-Benchmark](https://github.com/Zleap-AI/SAG-Benchmark)
- [zleap-sag2](https://pypi.org/project/zleap-sag2/)
- [SAG2 论文](https://arxiv.org/abs/2610.22588)
