# dsh-sag2-memory

面向 DeepSeek Harness 和其他 Agent 宿主的本地长期记忆插件。核心只需要 Python 3.11+ 和自带的 SQLite。首次启动会创建空库，支持离线检索、候选审核、遗忘、导入导出和审计。宿主可通过 CLI、MCP stdio、Python API 或 Harness 工具访问同一数据库。

## 发布状态

Node 和 Harness 用户可以从 npm 按包名安装 `dsh-sag2-memory`。Python 用户可从 GitHub Release 下载 wheel。该版本的 Assets 还提供 Python 源码包、离线插件包和 SHA-256 校验值。[npm 0.2.0](https://www.npmjs.com/package/dsh-sag2-memory/v/0.2.0) · [GitHub Release v0.2.0](https://github.com/shawndxl/dsh-sag2-memory/releases/tag/v0.2.0)

## 选择安装方式

以下命令使用 PowerShell。安装本地文件时，在下载目录执行对应命令。

| 使用场景 | 所需组件 | 安装命令 |
| --- | --- | --- |
| CLI、Python 或 MCP | Python 3.11+ | `python -m pip install --no-index ./dsh_sag2_memory-0.2.0-py3-none-any.whl` |
| 从源码安装 | Python 3.11+，在仓库根目录执行 | `python -m pip install .` |
| Node 宿主 | Node 22+ 和 Python 3.11+ | `npm install dsh-sag2-memory` |
| DeepSeek Harness | web profile 和 Python 3.11+ | 见下方 Harness 安装步骤 |

npm 包自带 Python 模块，基础检索可直接使用系统解释器。Node 宿主可用 `npm install --offline ./dsh-sag2-memory-0.2.0.tgz` 离线安装。PyPI 发布进度见[发布清单](docs/backlog.md#m4-外部安装与发布)。

## 第一次运行

安装 Python 包后，选择自己的范围和归属。下面用一个空的示例库完成候选审核。相同的环境变量也适用于 Harness 和 MCP。

```powershell
$env:DSH_SAG2_MEMORY_DB = Join-Path $PWD "example.sqlite"
$env:DSH_SAG2_MEMORY_SCOPES = "project:notes"
$env:DSH_SAG2_MEMORY_NAMESPACE = "project:notes"
$env:DSH_SAG2_MEMORY_OWNER = "user:alice"

dsh-sag2-memory init
$item = dsh-sag2-memory propose --text "Use SQLite for local notes" | ConvertFrom-Json
dsh-sag2-memory search --query "SQLite"
dsh-sag2-memory get $item.id --admin
dsh-sag2-memory commit $item.id --admin
dsh-sag2-memory search --query "SQLite"
```

首次搜索的 `hits` 为空。确认候选后，第二次搜索会返回相同的 `memId`、原文、来源、范围、有效期和分数。以下操作可检查遗忘与审计。

```powershell
dsh-sag2-memory export --output notes.json --admin
dsh-sag2-memory forget --id $item.id --reason "user request" --admin
dsh-sag2-memory rebuild --admin
dsh-sag2-memory search --query "SQLite"
dsh-sag2-memory export --include-forgotten --output audit.json --admin
```

遗忘会写入 tombstone，重建后搜索仍为空。SQLite 为审计保留原文，`--include-forgotten` 导出包含遗忘记录。之前导出的文件和独立快照也可能保留原文。

## 宿主与权限

| 配置 | 含义 |
| --- | --- |
| `DSH_SAG2_MEMORY_SCOPES` | 调用方授权列表，逗号分隔。兼容单数 `DSH_SAG2_MEMORY_SCOPE`。CLI 用可重复的 `--allow-scope`，MCP 启动用可重复的 `--scope` |
| `DSH_SAG2_MEMORY_NAMESPACE` | 新记忆的默认归属和搜索的默认过滤条件。可显式指定 `--namespace`。导入时仅填补缺失的归属 |
| `DSH_SAG2_MEMORY_OWNER` | 可选宿主主体，记入 `source.owner`。访问权限由授权列表决定 |
| `DSH_SAG2_MEMORY_ADMIN_SCOPES` | Harness 配置此项后注册三个管理工具。CLI 和 MCP 显式指定 `--admin` 时优先读取此列表，缺省沿用普通列表 |
| `DSH_SAG2_MEMORY_DB` | SQLite 路径，默认 `$DSH_HOME/data/dsh-sag2-memory.sqlite`。未设置 `DSH_HOME` 时使用 `~/.dsh` |
| `DSH_SAG2_MEMORY_PYTHON` | Node 调用的解释器路径，Windows 默认 `python`，其他平台默认 `python3` |
| `DSH_SAG2_MEMORY_TIMEOUT_MS` | Node 单次请求超时，默认 30000 毫秒，允许 1000 到 300000 |
| `DSH_SAG2_MEMORY_INDEX` | 可选 SAG2 快照路径，用于搜索。按下方命令单独构建 |

显式 CLI 参数优先。每条记忆的 `namespace` 是所属分区，`scope` 是共享范围。新候选默认只共享给自己的 namespace。持有 namespace 或任一共享范围即可读。创建、提交和遗忘要求同时持有 namespace 与全部共享范围。CLI 的 `propose --scope` 和 `import --scope` 控制共享对象。分支仅作为检索条件，指定分支时也会匹配通用记录。

宿主为不同身份固定进程授权，普通工具可查询、提议和读取有效记忆。将管理工具只提供给获准确认写入的宿主。CLI 的 `--admin` 是本地操作开关，文件访问由操作系统管理。

### DeepSeek Harness

在启动 Harness 的环境中设置上面的普通范围、namespace 和数据库路径。以下安装方式已用 Harness 0.2.2-rc.5 的 web profile 验证。

```powershell
$env:DSH_SAG2_MEMORY_SCOPES = "project:notes"
$env:DSH_SAG2_MEMORY_NAMESPACE = "project:notes"
$env:DSH_SAG2_MEMORY_PYTHON = (Get-Command python).Source
dsh plugin --profile web add dsh-sag2-memory
dsh --profile web --dump-config
```

离线安装时，设置相同的环境变量，然后在下载目录执行以下命令。

```powershell
$package = (Resolve-Path ./dsh-sag2-memory-0.2.0.tgz).Path
dsh plugin --profile web add --offline $package
dsh --profile web --dump-config
```

检查配置中是否包含 `dsh-sag2-memory`，重新启动对应 profile，使其继承环境变量。默认注册 `memory_search`、`memory_propose` 和 `memory_get`。启用管理范围后增加 `memory_commit`、`memory_forget` 和 `memory_rebuild`。每次调用使用独立本地 Python 进程。

### 其他 Agent 宿主

安装 Python 包，在宿主的 stdio 配置中启动以下进程。宿主可用 `tools/list` 检查工具列表。详见 [MCP 配置和请求示例](docs/mcp.md)。

```powershell
dsh-sag2-memory-mcp --scope project:notes --namespace project:notes --owner user:alice
```

## 从已有记忆迁移

支持 UTF-8 JSON 对象、数组和本项目导出的 JSON bundle，JSONL/NDJSON，以及 Markdown 标题、列表和段落。可读取 Mem0 的 `results`、`memories` 和 `memory`，以及 MCP server-memory 实体的 `observations`。每条 observation 生成一条候选，关系边跳过。通用记录的正文可用 `text`、`content`、`memory` 或 `value`。

```powershell
"# Notes`n- Prefer offline search" | Set-Content -Encoding utf8 notes.md
dsh-sag2-memory import --input notes.md --dry-run
$batch = dsh-sag2-memory import --input notes.md | ConvertFrom-Json
if ($batch.imported -gt 0) {
    dsh-sag2-memory get $batch.candidateIds[0] --admin
}
```

审核后可用 `dsh-sag2-memory commit $batch.candidateIds[0] --admin` 提交上述候选。预览返回 `wouldImport`、`duplicates`、`inactive` 和最多十条摘要，首次预览也无需建库。批量写入使用一个事务，重复导入跳过已存在的相同记忆。ID 冲突且内容有区别时保留原始 ID 并分配新 ID。

默认保留文件中的 namespace 与 scope。跨项目迁移时可显式重映射两者，并标明原插件。下面以 JSON 为例。

```powershell
dsh-sag2-memory import --input memories.json --source-plugin legacy --namespace project:notes --scope project:notes --dry-run
```

原始来源保存在 `source.original`，导入候选标记为 `verified: false`。已删除或带遗忘标记的记录始终跳过。`--include-inactive` 可额外导入过期、被替换和已拒绝的记录，仍需逐条确认。过期时间继续生效。

## 检索与离线降级

SQLite 保存事实、状态、审计和 tombstone。默认使用 FTS5 的 BM25 排序，状态为 `bm25`。缺少 FTS5 或没有可见命中时，使用授权范围内的关键词匹配，状态为 `fallback`。普通 `rebuild --admin` 重建 SQLite 全文索引。

可选 SAG2 使用当前授权、namespace、分支和有效期筛选后的记忆构建独立快照。下面从源码安装可选依赖，在同一环境中构建和查询。

```powershell
python -m pip install ".[sag2]"
$env:DSH_SAG2_MEMORY_INDEX = Join-Path $PWD "notes.sag2.sqlite"
dsh-sag2-memory rebuild --admin --sag2-index $env:DSH_SAG2_MEMORY_INDEX
dsh-sag2-memory search --query "offline search"
```

为每个授权视图选择独立路径。搜索先比对当前可见内容摘要。提交、遗忘、过期或筛选条件导致内容变化后，重新构建快照。快照过期、缺失或不可用时自动回到 SQLite，`trace.sag2Fallback` 分别为 `stale`、`missing`、`unavailable`。Harness 和 MCP 的 `memory_rebuild` 仅重建 SQLite 全文索引。

SAG2 默认在本地评分，状态为 `sag2-bm25`。只有 Python 宿主显式调用 `store.search(..., sag2=engine, jev=client, jev_policy=JevPolicy())` 时，外部评分器才会收到查询和授权候选。默认每次检索最多 20 条不同候选，单次超时 10 秒，重试 0 次。启用重试可能重复发送同一批候选。外部评分成功返回 `sag2-jev`，失败时返回本地评分并标记 `sag2-degraded`。

## 从源码构建和验证

在仓库根目录运行。使用空的构建目录，确保验收脚本能唯一识别 wheel 和 npm 压缩包。

```powershell
python -m pip install build
python -m pip install -e .
python -m unittest discover -s tests -v
node --test tests/adapter.test.mjs
python -m build --outdir dist/verified
npm pack --pack-destination dist/verified
python tests/smoke_install.py dist/verified
python benchmarks/offline.py
```

验收脚本在独立临时目录离线安装两种包，并检查 CLI、MCP、Node 工具、迁移和权限。离线基准使用 8 条合成查询，预热后重复 5 轮，报告 Recall@5、MRR@5、跨范围命中数和 p95 延迟。安装可选依赖后可复跑测试和基准验证 SAG2。

[源码仓库](https://github.com/shawndxl/dsh-sag2-memory) · [数据契约](schema/memory-item.schema.json) · [接口说明](docs/api-draft.md) · [MVP 规格](docs/mvp-spec.md) · [SAG2](https://pypi.org/project/zleap-sag2/) · [许可证](LICENSE)
