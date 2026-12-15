# 开发任务与验收

## M0 数据与契约

- [x] 为 `MemoryItem` v1 提供 JSON Schema 和运行时校验
- [x] 定义 namespace、授权范围、共享范围、owner 和分支的语义
- [x] 定义候选、提交、过期、遗忘、替换及导入状态
- [x] 记录 JSON-RPC 错误码与各检索路径的返回状态

## M1 本地存储与检索

- [x] 实现 SQLite 事实存储、墓碑、审计和索引元数据
- [x] 实现事务提交、重复提交保护、遗忘和重启恢复
- [x] 实现 FTS5/BM25 检索、关键词降级和索引重建
- [x] 检查读取范围、完整写权限和有效期
- [x] 支持 JSON 导出，以及 JSON、JSONL、Markdown、Mem0 和 MCP server-memory 导入
- [x] 测试预览、候选审核、去重、批次回滚和遗忘后重试

## M2 宿主接入

- [x] 实现 MCP stdio 服务和 Harness 插件，按管理员模式注册工具
- [x] 支持宿主配置授权范围、默认 namespace 和来源 owner
- [x] 返回命中来源、检索状态和 trace，测试跨范围隔离及删除后检索
- [ ] 补充其他 Agent 宿主的专用配置示例
- [ ] 增加可解释的过滤原因，避免披露未授权记忆

## M3 SAG2 增强

- [x] 按可见活动记忆构建 SAG2 快照，校验摘要并在失效时回退到 SQLite
- [x] 为 Python 宿主提供 JEV 启用开关、超时、重试和候选数量限制
- [x] 使用合成数据离线对比 SQLite 和可选 SAG2 的召回、排名、范围泄漏和延迟
- [ ] 实现本地重排模型适配器并扩展评测
- [ ] 在一万条记忆规模下验证本地查询的 p95 延迟目标

## M4 外部安装与发布

- [x] 构建 wheel、sdist 和 npm 包，使用 `twine check --strict` 验证 Python 发行包
- [x] 在 Windows 和 WSL Ubuntu 的临时环境中离线安装 wheel 和 npm 包，通过 CLI、MCP 和 Node 入口验证记忆生命周期
- [x] 在 DeepSeek Harness 0.2.2-rc.5 独立 web profile 中离线安装 npm 包，通过原生执行器验证普通和管理员工具
- [x] 配置 Windows 和 Ubuntu 的 GitHub Actions 工作流
- [x] 推送到 GitHub，确认两个平台的 [CI](https://github.com/shawndxl/dsh-sag2-memory/actions/runs/49478494538) 均通过
- [x] 发布 [GitHub Release v0.2.0](https://github.com/shawndxl/dsh-sag2-memory/releases/tag/v0.2.0)，从公开链接下载并核对 SHA-256 校验值，复验 wheel 和 npm 包的独立安装
- [ ] 发布到 PyPI，在干净环境中按包名安装并验证 CLI 和 MCP
- [x] 发布到 [npm 0.2.0](https://www.npmjs.com/package/dsh-sag2-memory/v/0.2.0)，在 Windows 和 Ubuntu 按包名安装，验证 Harness 0.2.2-rc.5 在线安装及原生工具调用

## 完成标准

- 每个任务有自动化测试或可复现命令。
- 涉及授权的操作覆盖正常调用和越权用例。
- 失败恢复保留事实存储、审计和墓碑。
- 外部用户可在干净环境中按文档安装、配置并完成一次记忆写入和检索。
