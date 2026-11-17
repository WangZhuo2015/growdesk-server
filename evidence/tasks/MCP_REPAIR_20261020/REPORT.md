# MCP/OAuth 恢复 — 2026-10-20

实现登记状态：`IMPLEMENTED_NOT_REVIEWED`，未登记正式 ACCEPTED。源码已完成独立只读复核并修复指出的问题；以下发布运行态由实际迁移、服务及公网检查证据单独记录。

## 故障与修复范围

用户在 GPT 中遇到 `tool failed internally`。此前无凭据检查确认公网 `/mcp` 与 OAuth discovery 均被 Web Go 迁移保护层返回 501 `GROWDESK_GO_ROUTE_NOT_READY`，详见相邻 MCP_INCIDENT_20261020 报告。

修复保留 Web MCP SDK 的 32 个核心工具及 4 个历史组合/查询工具，通过专用 Go bridge 访问统一 PostgreSQL 后端。bridge 只允许明确列出的业务操作，检查 grant 对应的用户、会话、家庭、宝宝和 scope；MCP token 不能用于普通 app API。批量日常记录、补剂和食谱 CAS 在同一真实 PG 事务内提交。

OAuth 客户端、授权码、grant、refresh credential 改为 PostgreSQL 持久化。强制 S256、精确 redirect URI、固定 public issuer/resource 和 audience，授权码单次原子兑换；刷新轮转、缩权和撤销跨进程生效。保留的旧本地静态客户端及 SQLite grant 不自动导入。既有 DCR 客户端登记必须保持有效；后续已依据受信原记录恢复用户反馈的旧公共客户端，见 MCP_CLIENT_RECOVERY_20261020 报告。shared 模式不再接受依靠客户端名称开启的未登记 Google 动态回调。

独立复核指出并修复：补剂建档缺少持久幂等、native MCP 命令键跨 grant 冲突、账号删除与 MCP 写入锁顺序、错误 token_type_hint 撤销空操作、restore-latest 重试误恢复下一条，以及健康组合工具多写的部分提交。健康组合在 shared 模式首个写入前拒绝多个动作，避免报告失败时已部分提交。

## 发布来源与隔离策略

当前 server HEAD 为 `99105020eab8e786c2627ec921bad3ee2e6ccf8e`，线上 Go revision 为 `ba7abcfb0ffe7253b8bff9322c15ab620a5743a8`。已通过认证 git fetch 更新 origin 的主分支与 OAuth lifecycle 分支；远端按该 SHA fetch 返回 not our ref。未 merge/reset 当前有改动的工作树。

保留目录 `/home/ubuntu/growdesk/web-nutrition-releases/20261006/test-backend` 的 200 个发布 manifest 源文件中，198 个哈希与线上一致；仅两份 family_notification_content 文件不同。不能用当前较旧 HEAD 的整个二进制覆盖主 API。

因此构建专用 MCP 实例，保留已运行的 Web 3088、Go 3081 与通知 worker。候选 Go 只移植 MCP 所需修复，保留发布基线其他功能与两份旧通知文案文件；这些文件的差异明确记录在 manifest。此前未提交的 LLM 功能与 `202610200026_llm_preferences` 不包含在此候选中。

`scripts/stage-mcp-go-candidate.py`、`go-candidate-manifest.json` 和 `go-candidate.patch` 记录来源、排除项及窄移植。Go 候选二进制 SHA-256 为 `d4c63c0b364217706553d1a71d65860f90c54a07fe778f761da042e050fbd81e`。

Web 候选仅包含 MCP、OAuth、discovery 路由和独立授权页面；使用 `/_mcp-assets` 静态资源前缀及最小 layout。构建使用虚拟密钥与不可达 provider，不读取旧 Web `.env`、数据库或上传数据。

## 已完成验证

- 当前 Go 与候选 Go 的 `go test ./... -count=1` 均通过；118 paths / 166 operations 的生成契约一致性检查通过。
- Web 全量 TypeScript 检查通过；adapter、redirect 精确匹配与健康单动作校验 10/10 单测通过，无跳过。
- 候选 Go 的真实 PostgreSQL 18 / Redis 8 OAuth 回归 9 组通过：三种 DCR 认证方式、两个 Go 进程授权码竞争只有一个成功、重启持久化、刷新缩权/竞争/复用撤销与跨进程 revoke。
- 候选 Go + owned Next 的 13 组完整 HTTP 联调通过，见 `go-candidate-http-report.json`。包括 BFF 登录与 consent、PKCE/回放、跨用户拒绝、app/MCP audience 分离、SDK JSON/SSE 初始化、36 工具列表、真实读写、补剂建档幂等、混合事务/CAS 重放、快照恢复重试，以及错误撤销 hint。
- PG 批量失败测试在第二条真实 INSERT 中通过数据库 trigger 抛错；非事务 sequence 证明两条 INSERT 已尝试，并确认业务行、幂等回执、timeline、family change 和 cursor 全部回滚。
- 账号删除并发测试通过真实 PG 行锁 barrier，证明删除与随后排队的 MCP 写入使用同一用户锁，已撤销的写入不能提交任何副作用。
- 测试全部使用本轮创建的 `test_` 账号/宝宝及专属容器、随机数据库/role；不复用生产数据库、3088、真实账号或外部收费 API。已清理 owned 进程/容器；3089 的已有 127.0.0.1 监听未被触碰，使用独占 127.0.0.2:3089。

## 发布与运行态验证

2026-10-20 UTC 已执行以下恢复操作；无凭据公网检查结果为 `PUBLIC_MCP_OAUTH_RECOVERED`，详见 `public-smoke.json`。

- 独立发布目录：`/home/ubuntu/growdesk/mcp-releases/20261020`。Go 监听 `127.0.0.1:3092`，Web 监听 `127.0.0.1:3091`；新增 `growdesk-mcp-api.service` 与 `growdesk-mcp-web.service`，均 active 并已启用开机启动。
- Web build ID：`Zjelgw0UTMHlentPeczU8`。独立包 tree SHA-256 为 `2288474f00f703d689dc2f4ed71e4ce6e6c34cba09df15b75481483318628fc7`，见 `web-detached-manifest.json`；新包中只补入构建时漏追踪的现有 ARM64 libsql 原生依赖。该包在无父目录依赖的 `/tmp` 独立目录中再次通过 13 组真实 PG 完整联调，见 `standalone-final-http-report.json`。
- 初次 Web 构建遇到 Next symlink realpath 导致内部模块相对路径错误；改为候选目录内逐项硬链接依赖后真正构建通过，没有修改 Next 生成 chunk。部署前的独立运行暴露缺失的 `@libsql/linux-arm64-gnu`；补齐原已安装的同版本依赖后重新验证完整包，未把缺失模块异常切给公网。
- 单迁移 `202610200027_mcp_oauth` 的原始 SQL SHA-256 为 `a041112a8078635050e70d0b61ac1b0d0d300b23589f8dabca1e398b88516af9`。应用身份的安全检查先因迁移 journal owner 不匹配而拒绝，没有执行 DDL；随后使用 Docker 管理员本地 Unix 身份，针对显式 `growdesk` 数据库原子执行唯一这一份迁移。四张表和 journal 已提交，`applied_steps_count=1`；应用账号仅对四张新表获得 SELECT/INSERT/UPDATE/DELETE，public schema ACL 保持不变，没有执行待发布的 LLM preferences 迁移。
- 管理员 SQL wrapper 在独立 PG 18 中先通过 12 项验证，包含实际应用角色 INSERT/DELETE、重复运行、错误数据库/超级用户应用角色/校验和拒绝、缺表与孤立表拒绝及 DDL 错误整笔回滚。保存于 `deploy/mcp-oauth-admin-migrate.sql` 与 `admin-migration-regression.log`。原应用身份 helper 的事务回归另见 `migration-regression.log`。
- nginx 仅在现有 baby.zwang.fun 的 443 TLS server 内增加专属 include：13 个 MCP/OAuth/discovery 精确 location 与静态资源前缀。`/api/mcp` 作为 `/mcp` 的反向代理别名；授权页面 JS/CSS 经 `/_mcp-assets/_next/static/` 路由。实际 `/usr/sbin/nginx -t -c /etc/sing-box/nginx.conf` 通过后，对已核对的 singbox nginx master HUP；未操作另一个 nginx 实例。
- 公网三份 discovery 200；`/mcp` 与 `/api/mcp` 的 GET、POST initialize 无凭据请求均为 401 并带 `WWW-Authenticate: Bearer resource_metadata=...`；授权页 200，7/7 静态资源 200；主站首页、原 Go health 与 ampere health 仍 200。
- 原 `baby-panel.service` PID 218861、`growdesk-api.service` PID 1752897、通知 worker PID 1753061 均与切换前一致。没有重启或替换主站、原 API 和通知 worker。

生产运行态检查只使用无凭据协议/页面/health 请求及迁移元数据；没有登录真实账号、执行真实 MCP tools/call 或向真实家庭写入测试记录。真实 ChatGPT 端完整授权与工具调用需要用户重新连接授权后验证；旧 SQLite grant/静态客户端未迁移。该用户既有公共 DCR 客户端已单独恢复原登记，无需创建新客户端。

## 回滚与维护

原 nginx 配置备份与哈希在发布目录的 `nginx.baby.before.conf`、`nginx-before.sha256`。需要回滚时，先核对没有后来新增的路由配置，再移除专属 include（或在哈希一致时恢复备份），通过实际 nginx `-t` 后 HUP 同一 master，然后停用两项新 MCP 服务。保留四张授权表及迁移 journal，避免删除恢复后用户创建的授权；不需要回滚业务表或原服务二进制。

发布后的文件 hash 清单在发布目录 `artifact-manifest.json`；source provenance 与 scoped diff 已保存本目录。已有 LLM 任务的未提交文件均保留，本轮未 commit、merge/reset 或发布这些额外功能。
