# MCP stdio 接入

服务通过 newline-delimited JSON-RPC 运行，标准输入接收请求，标准输出返回响应。日志不写入标准输出，便于宿主直接把进程当作 MCP server 管理。

## 启动

在已安装项目依赖的环境中执行：

```powershell
python -m dsh_sag2_memory.mcp_server `
  --db data/memory.sqlite --scope project:dafeiyu
```

`--scope` 是此服务实例固定使用的范围。调用方不会传入 `actorScopes`，避免模型或不可信 Agent 伪造身份。普通服务列出并提供 `memory_search`、`memory_propose` 和 `memory_get`。提交、遗忘和重建需要启动时添加 `--admin`，管理员服务才会在 `tools/list` 中暴露对应工具。

## DSH 配置示例

DSH 的具体配置文件名和插件声明字段取决于宿主版本。适配器可以使用下面的进程参数启动服务：

```json
{
  "name": "dsh-sag2-memory",
  "transport": "stdio",
  "command": "python",
  "args": [
    "-m",
    "dsh_sag2_memory.mcp_server",
    "--db",
    "data/memory.sqlite",
    "--scope",
    "project:dafeiyu"
  ]
}
```

## 工具调用约束

- `memory_search` 只返回通过服务固定 scope、namespace、branch、状态和有效期过滤的命中。
- `memory_propose` 创建候选，不会立即进入检索索引。
- `memory_commit` 只在管理员服务中可用，并要求管理员 scope 覆盖记忆和被替换的旧记忆。
- `memory_forget` 创建 tombstone，后续搜索不再返回该记忆。
- `memory_rebuild` 只在管理员服务中可用，只重建本地索引，不改变记忆状态。
