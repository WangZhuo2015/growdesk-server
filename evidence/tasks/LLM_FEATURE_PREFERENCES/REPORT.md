# LLM_FEATURE_PREFERENCES — 配置持久化、重试与模型来源

状态：`IMPLEMENTED_NOT_REVIEWED`。实现及定向复核完成；未提交、未运行生产迁移、未部署。

## 范围与基线

- 用户授权：保存 LLM API 选择；不同功能独立选择已有配置；对话出错允许安全重试；所有 AI 结果显示具体模型。
- 计划依据：`START_HERE.md`、`AGENTS.md`，计划 02 第 6 节、04、06、09。兼容 Web 在相邻仓库独立记录。
- 服务端基线：`99105020eab8e786c2627ec921bad3ee2e6ccf8e`，开始时工作区干净。
- 当前分支：`codex/llm-feature-preferences`。差异见 [diff.patch](diff.patch)，逐文件 SHA-256 见 [SOURCE_MANIFEST.json](SOURCE_MANIFEST.json)。
- Web 基线：`7a781995e3aee62e82fe45dd0db691a7e6be622f`；保留用户此前未提交的 ChatGPT 骨架，详见相邻仓库同名任务报告。

## 实现

`GET/PUT /api/v1/web/ai/preferences` 在 Go 与 TS 使用相同契约和 PostgreSQL `llm_preferences` 表。主键为验证身份的 `user_id + feature`，不同用户、不同功能互不覆盖；PUT 原子 upsert。客户端不能提供 owner，也不能提交密钥、URL 或 headers。MCP audience 不能用于此 Web API。用户导出包含选择，账号删除级联清理。

表中只存 `feature/source/profileId/modelId`。Web 使用自己的受控 profile 目录解析凭据并校验模型；共享模式通过已验证 Bearer 访问本 API，连接失败不会回落到本地存储。原生处理器继续使用既有服务端配置，本任务为它们补全模型来源元数据。

新增迁移为 `prisma/migrations/202610200026_llm_preferences/migration.sql`。没有修改或重放生产数据库。

对 Web message append 新增可选 `claim: true`：在 session 行锁内竞争稳定消息 ID，首次创建返回 `created: true`，重放返回 false。Go/TS 共用此持久化协议，防止跨实例同一 turn/attempt 再次调用模型。未传 claim 的原有响应形状保持兼容。完整重试决策与 UI 在 Web 任务实现。

AI provider JSON/SSE 返回的 model 优先于请求模型；没有上游型号时记录已配置的请求模型。原生结果、terminal events、run DTO、对话历史和 Passport assistant.final 带 `llm`；持久化在已有 message tools_json marker/result_ref，确认草稿时继续保留。模型标识过滤控制字符、URL 式回显和 API key 回显，最长 200 个 Unicode 字符。旧历史缺少元数据返回 null。

ASR 结果及事件提供具体型号和 `modelBasis`（reported/requested）；TTS start 提供实际发起请求的配置型号并标记 requested。不会把配置型号谎称为供应商确认的型号。

OpenAPI 快照由当前 contracts build 生成；当前为 113 paths、161 operations、57 schemas。

## 验证

所有数据库集成使用本次 owned Docker PostgreSQL 18/Redis 8、随机回环端口、test_runner 和独立 test 数据库。凭据由 runner 生成且不入库报告；测试身份均 test_ 前缀，容器及临时 manifest 清理。没有读取生产 secrets、连接生产、调用计费模型或真实推送。

| 检查 | 结果 / 证据 |
| --- | --- |
| `env -u DATABASE_URL -u TEST_DATABASE_URL npm run backend:build` | 通过；[build.log](build.log) |
| `env -u DATABASE_URL -u TEST_DATABASE_URL go test ./internal/backend` | 通过；[go-tests.log](go-tests.log) |
| `node --import tsx --test apps/worker/tests/ai-provider.test.ts apps/api/tests/ai-model-info.test.ts` | 7/7；[provider-tests.log](provider-tests.log) |
| `env -u DATABASE_URL -u TEST_DATABASE_URL npm run backend:contracts:check` | 通过，113 paths / 161 operations；[contract-check.log](contract-check.log) |
| `env -u DATABASE_URL -u TEST_DATABASE_URL npm run backend:db:validate` | schema valid，26 个迁移文件；[schema-validation.log](schema-validation.log) |
| Prisma migrate diff：完整迁移历史 → schema，独立 owned shadow DB | **exit 2**；current/HEAD 均有相同的 33 个表差异。规范化 diff 完全一致，新增 llm_preferences 无漂移；[对照日志](schema-drift-comparison.log)、[current](schema-drift-current.txt)、[HEAD](schema-drift-head.txt) |
| `tests/integration/llm-preferences.test.ts` 经 owned runner 执行 | 1/1；[preferences-integration.log](preferences-integration.log) |
| Go/TS 同 PG differential（含 LLM preferences 与 append claim） | 77 个响应/状态观测一致；执行细节见 [integration-details.md](integration-details.md) |
| `tests/integration/web-ai-session-regression.test.ts` 经 owned runner 执行 | 12/12；执行细节见 [integration-details.md](integration-details.md) |
| `git diff --check` | 通过 |

preferences 集成逐项覆盖匿名拒绝、用户隔离、不同功能并发保存、同功能覆盖、多余字段/凭据/伪造 owner 拒绝、MCP audience 拒绝，以及关闭并重建 API app/database context 后读回原选择。claim 集成验证并发只有一个 created=true、重放 false、数据库只有一行；Go 与 TS 能相互读回。

上游模型单元测试使用可控 HTTP/stream，仅替代外部 provider；真实 PostgreSQL 权限、事务与竞争行为没有用 mock 代替。

完整 migration-to-schema 检查没有通过：使用 `git archive HEAD prisma/schema.prisma prisma/migrations` 导出任务前源文件，在同一 owned PG18 容器内用不同 shadow 数据库分别运行相同 diff。两者都退出 2、各 33 张 changed tables、规范化输出相同；已确认是 HEAD 自带漂移，没有通过修改旧迁移或忽略退出码来伪造通过。此项应由独立 schema 整理任务处理。

## 复核与发布边界

Luna max 子代理分别实现/复核服务端、Web 配置和 Web 对话，独立 Web reviewer 最终未发现剩余高置信 P1/P2。此记录不替代项目 ACCEPTED 或发布门禁。

上线时需要执行新增 PG 迁移，并配套发布后端和 Web；既有 schema 漂移需在发布门禁单独审查。旧后端没有 claim 能力时，新 Web 会明确拒绝不确定执行，不能静默降级。尚未进行浏览器/真机端到端检查和真实付费模型 smoke；此次未修改 iOS UI，也未同步其固定契约快照。Web 界面入口、回归结果与用户既有改动边界见相邻任务报告。
