# 首批 Backlog

这些任务构成 M0 到 M2 的第一批可执行工作。每项任务都应补充测试和运行记录后再关闭。

## M0 数据与契约

- [x] 为 `MemoryItem` 增加 JSON Schema 和运行时校验
- [x] 定义 namespace、scope、branch 的匹配规则
- [x] 定义候选、提交、拒绝、过期、遗忘和 supersedes 的状态转移
- [x] 定义错误码和 `degraded` 检索状态
- [x] 定义导入导出 JSON 的 schema 版本策略

## M1 本地存储与检索

- [x] 创建 SQLite facts、tombstones、audit 和 index metadata 表
- [x] 实现原子提交和服务重启恢复
- [x] 实现 BM25 离线检索
- [x] 实现范围过滤和过期过滤
- [x] 实现索引重建和摘要校验
- [x] 实现 CLI 的 propose、commit、search、get、forget、export、rebuild

## M2 DSH 接入

- [x] 实现 MCP stdio server
- [x] 提供 DSH 配置和启动示例
- [ ] 为大肥鱼增加旁路适配器
- [ ] 返回命中来源、过滤原因和检索 trace
- [x] 增加跨 Agent 泄漏、删除后召回和导入导出 round-trip 测试

## M3 SAG2 增强

- [x] 通过 `zleap-sag2` 公共 API 接入可选 SAG2 快照适配器
- [ ] 添加 DSH 侧 JEV 超时、重试、成本和隐私配置
- [ ] 添加本地 reranker 适配器
- [ ] 对比 BM25、SAG2 和本地 reranker 的 DSH benchmark 结果

## Definition of Done

- 每个任务有自动化测试或可复现命令。
- 所有涉及 namespace 的操作都有正向和越权用例。
- 失败恢复不会丢失事实存储或 tombstone。
- 文档中的命令在干净环境中可以运行。
