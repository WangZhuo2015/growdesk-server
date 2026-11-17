# 既有 ChatGPT OAuth 客户端恢复

实现登记：`IMPLEMENTED_NOT_REVIEWED`。本任务只处理用户提供的既有动态公共客户端登记；运行态恢复结果单独记录。

## 根因

用户两次授权链接使用相同旧 client ID，第二次仅更换 PKCE challenge。Go 公开客户端查询返回 404，Web 授权预检查返回 `invalid_client / Client not found`，因此在 redirect 比较之前就已失败。前次只建议删除/重建连接，未解决现有客户端登记应持续有效的问题。

[OpenAI 官方认证说明](https://developers.openai.com/plugins/build/auth) 与 [官方故障排查](https://developers.openai.com/plugins/deploy/troubleshooting) 要求保留 ChatGPT 已注册的 DCR 客户端及其认证配置；ChatGPT 会复用这些凭据，不能仅用刷新用户访问令牌替代客户端恢复。

行政恢复时对旧 SQLite 的目标 `OAuthClient` 单行进行只读公开元数据核对，未读取密钥值、token、授权码或用户业务表。确认该 ID 原始登记确实存在，`client_name=ChatGPT`、`token_endpoint_auth_method=none`、`clientSecret IS NULL=true`、`isDynamic=true`，精确回调与用户链接一致；grant types 为 authorization_code/refresh_token，response type 为 code，与 Go 一致。

这条登记来自迁移前的受信服务端记录，没有根据 URL 自行认领一个未知 ID。受信公开 JSON 的 SHA-256 为 `8d31c5edd92089fba9889ec3a15a22e14f5869b3730d684546763aaf5b1a7603`。用户的 state 与 PKCE challenge 未保存到 evidence。

## 修复范围

`scripts/restore-mcp-public-client.mjs` 只接受 operator 显式提供的受信旧公共客户端 JSON、精确期望 ID 与 test/production 模式。严格字段白名单、HTTPS 回调、scope 上界、动态登记及原始时间校验；任何 secret 字段或 confidential 客户端均拒绝。CLI 没有暴露新的 HTTP 认领接口。

PostgreSQL 事务内按 client ID 加锁：缺失时插入相同 ID 和原公开登记；已存在且全部一致时不写；冲突则失败回滚。保留原创建时间与认证方式，不能通过恢复覆盖现有登记。数据库连接显式解析并核验非超级用户身份；test 模式只能连接 owned 回环、非默认端口与 test_ 数据库/role。

仅恢复 OAuth 客户端登记，后续仍须经过新后端的用户登录、宝宝归属检查、显式授权、S256、精确回调、resource/audience 绑定及单次 code 兑换。旧访问/刷新令牌、旧 consent 或伪造 principal 不随登记恢复。

## 验证与运行态

- 最终真实 owned PostgreSQL 18 / Redis 8 回归 8 项通过，见 `public-client-restore-integration.json`：恢复前 404、不安全元数据拒绝、连接目标约束、并发仅一条 INSERT 与一条 no-op、原元数据/null secret 保留、冲突不覆盖、恢复后 S256 + MCP audience，以及已核对的 Docker 私网实际地址分支。
- 冻结 Web/Go 产物真实联调 14 组通过，见 `web-legacy-client-integration.json`：合成旧 ID 的 Web consent 先失败，恢复同 ID 后继续 BFF 登录、授权、标准 form-urlencoded token 兑换、回放拒绝、工具读写/幂等/事务/撤销及并发回归。Web 纯测试另为 10/10，无跳过。
- 实际本机 PostgreSQL 使用 Docker 内部地址；production 操作通过 `--trusted-private-host` 固定已核对的 RFC1918 IPv4，连接后再核验无掩码 server address、database、role 和非 superuser 身份。该选项拒绝 test 模式、公开 IP、不同目标及 URL query 覆盖。选项及 `host(inet_server_addr())` 地址比较已完成独立只读复核。之前两次连接约束在 DML 前安全拒绝；最终 Docker 分支已通过真实 owned 测试。
- 2026-10-20 UTC，通过现有托管应用环境执行 operator CLI，结果 `restored client_id=...`、exit 0。仅插入这一条原公共客户端，未重启服务，未迁移用户 token/grant/consent。
- 恢复后的 Go 公开 metadata 查询为 200，同一 ID、原回调、原 scope 和 none 认证均保持一致。公网授权无会话只读预检查由 400 `Client not found` 变为 200，且 `authenticated=false`，仍要求正常登录授权。见 `recovery-runtime.json`。

用户现在可在原连接点击重连完成真实 ChatGPT 授权，无需重新创建客户端。登记继续持久化于 PostgreSQL。未执行真实用户登录或 MCP tools/call，未向真实家庭写入测试数据。实现登记状态不等同于正式 ACCEPTED。
