# LLM settings Go candidate

状态：`IMPLEMENTED_NOT_REVIEWED`。

- MCP 输入候选：`/tmp/growdesk-mcp-candidate-20261020`。只从原 manifest 的哈希清单中选择并校验公开 Go/契约/迁移文件；未对候选全树做递归扫描。
- 原 manifest 没有 `publicfiles` 字段；具体已校验路径与散列见 `SOURCE_MANIFEST.json`。
- 新候选：`/tmp/growdesk-llm-settings-candidate-20261023`。OpenAPI 计数：166 → 168。
- 改动只覆盖 preferences handler/register/strict body check/contract/model/migration/export/soft-delete cleanup，以及 Web AI message claim 的 Go handler 与公开契约；既有 MCP 文件、passport/stream diagnostics 按源 manifest 保留。
- 已完成验证：候选 `go test ./...` exit 0（go-test-all.log），Go 1.27 离线 build exit 0，真实 owned PG/Redis HTTP 偏好保存及 OS 重启读回通过（preferences-integration.log），MCP OAuth 9组真实事务/跨进程恢复回归通过（mcp-oauth-regression.log/json）。
- 二进制 SHA-256：`18e40d3b0f9b02499a9beb43f4d408b53412fa62dd39cd04a2f9b2bdbb20cff4`。
- 未读取 `.env`/凭据/生产数据库，未部署、未提交，未调用外部付费 API。

差异：`DIFF.patch`。来源和输出散列：`SOURCE_MANIFEST.json` 及候选根 `manifest.json`。
