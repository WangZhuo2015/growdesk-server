# MCP 调用失败排查 — 2026-10-20

状态：`DIAGNOSED_NOT_FIXED`。本轮仅诊断；未改业务源代码、未部署、未重启、未迁移数据库。

## 已确认的故障

用户在 GPT 看到 `tool failed internally`。2026-10-20 15:14 UTC 前后的无凭据运行态检查确认，公网 `https://baby.zwang.fun` 的 MCP 和 OAuth discovery 被 Web 迁移保护层直接拒绝。

| 地址 / 方法 | 状态 | 结果 |
| --- | --- | --- |
| `https://baby.zwang.fun/mcp` GET | 501 | GROWDESK_GO_ROUTE_NOT_READY |
| 同址 POST initialize（无 Bearer，不执行 tools/call） | 501 | 同上 |
| `https://baby.zwang.fun/.well-known/oauth-protected-resource/mcp` GET | 501 | 同上 |
| `https://baby.zwang.fun/.well-known/oauth-authorization-server` GET | 501 | 同上 |
| `http://127.0.0.1:3088/mcp` GET | 501 | 同上，说明拒绝来自 Web 而非公网网络 |
| `http://127.0.0.1:3180/health/live` GET | 200 | growdesk-api status ok |
| `https://ampere.zwang.fun:8443/health/live` GET | 200 | growdesk-api status ok |
| `http://127.0.0.1:3081/mcp` POST initialize（无 Bearer） | 401 | Go API 的认证入口可达 |
| 同 Go 地址的 OAuth discovery GET | 200 | metadata 可达；未做授权/工具互通验证 |

501 响应没有 WWW-Authenticate 挑战，正文为：

```json
{"error":"此功能尚未由 Go 服务端接管，已阻止回退到 Web 本地状态。","code":"GROWDESK_GO_ROUTE_NOT_READY"}
```

因此可以确认公网 MCP 当前不可用。用户没有提供客户端请求 ID、工具名或准确时间，不能把某一条 GPT 失败记录与服务端日志逐条关联；上述入口故障本身足以解释调用失败。

## 路径与原因

公网 baby.zwang.fun 的 nginx 转向 Web。Web `proxy.ts:19-35` 对 shared backend 模式下所有未被 `isBridgedMethod` 接管的路径返回 501；matcher 包含 `/mcp`、`/oauth`、`/.well-known`。`lib/growdesk/bridge-policy.ts` 的 allowlist 包含 MCP usage API，但没有协议和 OAuth 路径，所以请求在进入 MCP handler/认证/工具逻辑之前就结束。

`baby-panel.service` active/running，2026-10-20 14:01:26 UTC 启动。Go API service 也 active/running。近期 journal 没有对应 MCP exception 并不说明 MCP 正常：前置 guard 返回的是普通 HTTP 501，不必产生异常日志。

任务前 Web HEAD `7a781995e3aee62e82fe45dd0db691a7e6be622f` 的 allowlist 同样没有 MCP/OAuth；本次此前 LLM 配置改动只增加 AI preferences/ChatGPT route 项，没有修改 proxy 或 MCP/OAuth 源码。没有证据表明刚才的未部署 LLM 配置实现引入了此故障。

## 恢复范围

仅把 MCP/OAuth 加入 allowlist 不能证明恢复。当前 server 源码的 Go/TS 原生 MCP 都只列出 `create_supplement_product`，未覆盖旧 Web 32 工具契约。Go OAuth discovery、授权流程、token/session/scope 关联和撤销实现还有互通缺口。此类代码差异由 Luna max 子代理只读核对，未对生产授权或真实数据进行验证。

正确修复需要明确统一 MCP/OAuth 的实际后端，补齐旧协议入口与工具适配、校验 public issuer/audience 及授权会话/scope，再在独立 test_ 租户和 owned PostgreSQL/Redis 中验证 discovery → authorize/S256 → token → initialize/list/call → revoke 全链路，最后单独安排发布。不能为恢复表象而取消迁移保护或切回真实旧 SQLite。

## 本轮检查边界

- 仅查询服务/容器/监听状态、非敏感路由配置、筛选并脱敏的日志、无凭据 health/discovery/MCP 握手响应。
- 没有读取生产密钥或数据库，没有借用用户 OAuth token，没有执行任何真实 MCP tools/call、业务写入、推送或外部付费模型调用。
- 保留此前未提交的 LLM 功能实现；本诊断任务 source diff 为零，只新增本报告。没有宣称已修好或已上线。
