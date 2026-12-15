# MCP stdio 接入

安装 Python 包后，使用 `dsh-sag2-memory-mcp` 或 `python -m dsh_sag2_memory.mcp_server`。服务从标准输入逐行读取 JSON-RPC 消息，标准输出逐行返回 JSON。协议版本为 `2024-11-05`。

## 宿主配置

支持 `mcpServers` 的宿主可以使用以下配置。命令需要能从宿主进程的 PATH 找到，也可以改用虚拟环境中的可执行文件绝对路径。默认数据库位于 `~/.dsh/data/dsh-sag2-memory.sqlite`，可用 `--db` 或 `DSH_SAG2_MEMORY_DB` 指定。

```json
{
  "mcpServers": {
    "local-memory": {
      "command": "dsh-sag2-memory-mcp",
      "args": ["--scope", "project:notes", "--namespace", "project:notes", "--owner", "user:alice"]
    }
  }
}
```

`--scope` 可重复，省略时读取 `DSH_SAG2_MEMORY_SCOPES`。宿主在启动时确定权限，工具参数无法扩大授权。普通实例提供三个工具。

- `memory_propose` 创建候选。设置了默认 namespace 时，工具可省略该参数。共享范围默认只包含目标 namespace。服务写入配置的 owner 并标记来源待核验。
- `memory_search` 查询当前有效且可见的记录。使用 `--sag2-index` 或 `DSH_SAG2_MEMORY_INDEX` 可指定已构建的授权快照。
- `memory_get` 按 ID 读取有效记录。候选、已遗忘、已过期和尚未生效的记录对普通调用隐藏。

需要审核权限时，另起一个受信任的实例。将以下命令配置给拥有管理权限的宿主即可。

```powershell
dsh-sag2-memory-mcp --scope project:notes --admin
```

管理员可通过 `memory_get` 审核候选，使用 `memory_commit` 提交、`memory_forget` 遗忘、`memory_rebuild` 重建 SQLite 全文索引。写入权限必须覆盖 namespace 和全部共享范围。使用 `supersedes` 替换旧记录时还会检查旧记录的状态、归属和写权限。

## 请求示例

启动普通实例后，每行发送一条消息。下面的候选需要管理员提交后才能出现在搜索结果中。

```jsonl
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"example","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"memory_propose","arguments":{"kind":"fact","text":"Use SQLite for offline search","source":{"type":"user"}}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"memory_search","arguments":{"query":"SQLite","topK":5}}}
```

候选 ID 在响应的 `result.structuredContent.id` 中。宿主也可以读取 `result.content[0].text`。导入、导出和 SAG2 快照构建使用 [CLI](../README.md)。
