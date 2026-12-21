# LLM 设置持久化与快速选择 — 2026-10-23

实现登记：`IMPLEMENTED_NOT_REVIEWED`。独立定向复核已执行；不登记项目正式 ACCEPTED。
运行状态：2026-10-23 UTC 已激活不可变发布包；公网无凭据检查全部通过。

## 用户行为

- 聊天、每日日报、育儿建议、记录解析、营养识别、生长/医疗 OCR、语音整理可分别保存已有 API profile/model，按登录用户与功能持久化到 PostgreSQL。ChatGPT 套餐当前用于聊天。
- 同一 profile 使用其受控的文本或视觉型号；浏览器不提交凭据、地址或 owner。
- 模型目录与已保存选择使用按用户分隔的 sessionStorage 白名单元数据缓存；打开先恢复，后台刷新。退出/换账号会清理，服务端仍验证实际授权。
- ChatGPT 慢请求不锁住 API 或其他功能。每项独立串行保存，快速连续改选最终保存最后一项。晚到的模型目录响应不能覆盖用户新选择。

## 来源与发布边界

主 API 的 `ba7abcf...` 源码缺口尚未补齐，故不替换主 API 3081。新增设置 GET/PUT 与显式 message claim POST 由同源增量构建的专用 Go 3092 处理；其他请求仍走 3081。MCP Web 3091 与 Nginx 不改。

Web 从 Git HEAD `7a781995e3aee62e82fe45dd0db691a7e6be622f` 加明确 LLM donor 和已有 ChatGPT 骨架构建，没有复制其他 dirty 工作。源码散列见 web-source-manifest.json，Go 窄移植见相邻 LLM_SETTINGS_GO_CANDIDATE_20261023。

Web BUILD_ID：`xOm_F6iBgbl39v_Pv2UgE`。完整脱离依赖的 standalone tree SHA256：`642af5eac1bfba53113254475c595e9991e861d813fd7891345b95e3be314f9e`。
Go 二进制：`18e40d3b0f9b02499a9beb43f4d408b53412fa62dd39cd04a2f9b2bdbb20cff4`。

构建使用独立私有依赖副本、虚拟 key、不可达 provider，不读生产 .env/profile/数据库。整个源快照、standalone 与准备好的 release 均通过文件名/链接元数据审计。生产配置只通过原 systemd 环境注入；LLM_PROFILES_FILE/CHATGPT_PLAN_FILE 显式引用原配置位置。主 Web SQLite 兜底指向不可打开的 /proc 哨兵，shared guard 保持生效。既有管理员 LLM_PROFILE override 保持兼容，个人保存项优先。

## 已完成验证

- Web 受影响回归：118 tests，0 fail/skip；web-unit.log。
- 全量 TypeScript、最终 Next build：exit 0；web-typecheck.log / web-build.log。
- Playwright 真组件专项：1/1，包括 GPT 请求挂起时选 API、缓存重开、账号隔离、快速改选与晚到目录竞争；tests/unit/llm-preferences-ui.test.mjs，独立 reviewer 同样通过。
- 真实 Go + owned PG18/Redis8：并发保存五种任务、隔离 test_ 用户、匿名/MCP audience/伪 owner/额外凭据拒绝、Go OS 重启后读回；integration.log 与 candidate preferences-integration.log。
- 最终脱离构建目录的 Next + 两个 Go + owned PG：真实 BFF 登录/CSRF、五项并发保存、真实任务调用使用对应模型及匹配虚拟凭据、Web OS 重启恢复、sidecar 关闭后拒绝回退；web-integration.log。外部 LLM 仅回环 HTTP stub，无付费 API。
- Go 全套和 MCP OAuth 9组事务/跨进程回归通过；候选目录内日志。
- 单表 026 迁移 wrapper：最终真实 PG 测试通过 checksum、最小 ACL、幂等、错库/错角色/孤表拒绝、DDL 真实失败回滚及 public shadow 函数不被调用；admin-migration-shadow-hardening.log。
- 全部测试仅新建 owned 容器及 test_ 用户，清理完成；没有登录真实账号或向真实家庭写入测试数据。

初轮新 BFF harness 把 Next 正常 SIGTERM exit 143 当成失败，已按实际进程语义修正允许 0/-SIGTERM/128+SIGTERM，仍拒绝其他退出。最终所有场景重新通过。源历史 Prisma 33表漂移是已有问题，本次只隔离增量026，不重放或修补旧迁移。

## 复核

Luna max 分别复核 UI、路由/配置、单表迁移及发布映射。发现并修复 GPT 慢响应覆盖新选项、sidecar 过宽路由、迁移 public-first search_path、依赖硬链接与缺少最终树审计；保留真实失败及修复证据。

## 回滚

发布包：`/home/ubuntu/growdesk/llm-settings-releases/20261023`。
安装器明确只将 api-override 挂到 growdesk-mcp-api.service，将 web-override 挂到 baby-panel.service。旧主站 .next 与旧 Go/MCP release 保留。失败时仅移除本轮且散列匹配的两个 drop-in 后重启对应服务。保留新表和 journal，避免删除已保存的选择。

## 实际运行核对

- baby-panel.service PID 1154557、growdesk-mcp-api.service PID 1154404，均active。LLM激活当时主Go API仍为PID1752897、原f0bf9f85…二进制；随后独立Passport修复切换为PID3332735/bf1684a1…，见对应发布报告。
- MCP Web有Requires依赖，API重启时由systemd联动恢复，现PID1154407；其原release、ExecStart及Nginx路由未改。第一次把PID变化误判为无关变更，已自动回滚并增加明确依赖处理后成功激活。
- 026 journal checksum与原SQL一致，applied_steps_count=1；设置表应用角色恰为DELETE/INSERT/SELECT/UPDATE。
- 首次迁移因生产postgres的默认ALL ACL安全拒绝，事务未留下表/journal，服务未动。之后在owned PG复现并加入仅新表REVOKE/GRANT收敛；全局默认ACL未改。被拒准备包保留在20261023-rejected-default-acl。
- 公网首页200、preferences/chatgpt匿名401、MCP匿名401、discovery200，三个公开JS与部署包SHA一致，主API/sidecar/ampere健康200。见public-smoke.json。没有以真实账号执行行为测试或写入真实家庭。
- 更完整的实际用户付费模型与设备体验仍由真实使用观察；隔离模型测试只替代外部provider。
