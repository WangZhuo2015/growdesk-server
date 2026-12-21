# 多功能 ChatGPT 模型选择 — 2026-10-23

实现登记：IMPLEMENTED_NOT_REVIEWED。独立定向 review 无新增P1/P2阻断；固定Web包已发布，公网/settings为200。不登记正式ACCEPTED。

## 行为与范围

此前设置和服务端都将 ChatGPT 限制在聊天：其他任务只有 API 下拉框，非聊天 ChatGPT preference 被拒绝，任务执行也仍走 API。现七项功能（日报、育儿建议、记录解析、营养识别、生长OCR、医疗OCR、语音助手）均可在统一 /settings 选择来源、账号和模型，并按认证用户/功能持久化。

- API 与 ChatGPT 各走对应执行链。Responses adapter 从可信请求范围取得 owner/profile/model，只携带 ChatGPT 凭据；不复制 API 自定义头或 key。
- 文字/JSON/图片任务走真实 Responses SSE；只有完整成功终端和纯文本输出可作为任务结果，失败/取消/截断/拒绝/工具输出不能伪装成成功，不自动改用 API。
- 语音 agent 采用同一 owner 的 ChatGPT backend，保留已有工具权限、同步取消与超时转后台策略。GPT 选择不要求另有 API key。
- 三项图片功能在 UI 和服务端均按 image 能力校验。各功能保留独立最新选择保存队列；账号/模型目录由父控件共用并按用户、profile 缓存白名单 metadata，不保存凭据。GPT状态/catalog未完成不锁住API选择。
- 只修改旧 Web 兼容层；没有 Go API、DB migration、MCP、Passport 或 TTS 的本轮修改。搜索未调用LLM，继续不提供搜索模型选择。

精确变更见 feature-scope.patch。690个既有源码逐项哈希验证后叠加19个明确donor，未发布其它dirty修改；来源清单与产物清单分别见source-manifest.json与artifact-manifest.json。所有19个工作区donor与已测快照一致。冻结后子代理另加的未运行测试经精确hash和单插入diff撤去，不计入验收。

## 验证

- ChatGPT/LLM关键回归69/69通过，无skip，含真实loopback API来源测试与owner/model/JSON/image/失败/取消/截断测试。首轮发现类型收窄和旧VM fixture漏依赖，均修复并重跑；首轮日志保留。
- 实际React/Chromium组件与导航5/5通过；包含7项GPT PUT、能力过滤、GPT请求挂起时API可选、缓存/账号隔离/晚到响应/最新保存、统一页直达与compact关闭回调。
- 最终Next production build、全量TypeScript及postbuild exit0，构建仅无私密数据的独立副本、虚拟key、不可达provider。已脱离父目录依赖测试standalone，补齐可选原生模块，metadata审计PASS。
- owned真实PG18/Redis8 + 两Go进程 + Next/BFF：真实测试账号与家庭宝宝、token刷新、owner模型目录与持久化、真实文字解析/营养图片/同步语音、失败/取消/截断无API降级、用户2继续独立API、OS重启恢复、sidecar故障failclosed及清理均PASS。外部GPT/API仅loopback替身，非loopback网络强制拒绝，没有真实计费或推送。
- 同一真实Next上Chromium逐项给全部7功能选GPT、保存200、刷新GET恢复；图片功能不列text-only模型，320/390/1280无横向溢出。截图/tmp/growdesk-gpt-features-screenshots-20261023/settings-gpt-{320,390,1280}.png，390已目检。
- 固定Web发布器13/13隔离恢复测试通过，真实/run文件owner/mode、no-replace、receipt恢复/自动回滚、90/91保护、未知文件及.next/server新增代码拒绝；仅.next/cache/与data/新增运行文件例外，已有manifest条目仍逐个hash。root准备包audit PASS。

测试证据：backend-regression-tests.log、ui-regression-tests.log、owned-real-next-tests.log、publisher-recovery-tests.log、build.log、prepared-root-audit.json。

## 发布与回滚

准备包/home/ubuntu/growdesk/gpt-features-releases/20261023，4588文件、4个内部链接。artifact manifest SHA256 c5b5c70837699753f1393660a97fef30879a119a8fddef79000bdd89f9a91d02；source manifest SHA256 ea9b483da79e3525276b3483de1bb0d93234995c7bf813ba4b1a3b42d2a9a9f6。

固定发布器deploy/gpt-features-web.py仅添加92-gpt-features-20261023.conf并重启baby-panel。保留原90/91、空ExecStartPre及统一设置旧launcher。root私有receipt /var/lib/growdesk-gpt-features/20261023。回滚命令：sudo -n python3 -B deploy/gpt-features-web.py rollback；只去除匹配本轮SHA的92并恢复统一设置版本，不删除偏好或业务数据。

2026-10-23 17:09:48 UTC 已完成本轮切换：Web PID3674944，active；主API3332735、MCP API1154404、MCP Web1154407均保持active及原PID。90/91原配置保留，92指向新launcher，ExecStartPre仍为空。发布readiness与紧接着的root post-deploy全manifest audit均PASS。

公开匿名/settings、首页200；preferences/chatgpt匿名401；MCP匿名401/discovery200。设置页引用的全部20个JS资源均200且SHA与新包一致。没有登录生产账号、调用真实模型或写入真实家庭。具体见public-smoke.json、deploy-result.json、deploy-receipt.public.json和post-deploy-audit.json。

验证边界：未用真实家庭或生产ChatGPT凭据做功能测试；模型和账号权益仍以其服务端授权及实际catalog为准。原有聊天中text-only模型附图会被后端明确拒绝，以及缓存刷新失败时保留可操作缓存，均经旧发布基线比对确认非本轮新行为。
