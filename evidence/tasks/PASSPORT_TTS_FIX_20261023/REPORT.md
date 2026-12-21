# AI Passport / TTS 修复与分支整合

- 任务：PASSPORT_TTS_FIX_20261023。
- 整体状态：IMPLEMENTED_NOT_REVIEWED。已独立复核并应用的最小 TTS/代理日志修复，与尚未发布的 Go 连接候选分开记录；不声明完整验收。
- 根工作区基线：`codex/llm-feature-preferences` / `99105020eab8e786c2627ec921bad3ee2e6ccf8e`。原有已修改和未跟踪文件均保留。
- 用户授权：诊断后要求处理故障，并要求检查 GitHub 其他分支、整合相关提交。用户另表示将补充线上源码。
- 计划依据：START_HERE、AGENTS、计划 02 的身份/AI 超时及取消约束、04 的语音恢复范围、06 的隔离测试与独立 review 要求。

## 2026-10-23 最终来源恢复与连接修复发布

后续进展已完成，覆盖下文早期“待源码/未发布”的历史状态。实现登记仍为 `IMPLEMENTED_NOT_REVIEWED`，不登记项目正式 ACCEPTED；独立复核与运行发布事实分开记录。

- GitHub 新提交 `b5aecc5f0b9d934148dee38da659da6e6e85e17c` 已在隔离的 `codex/passport-recovery-20261023` 分支快进合并；根 dirty 工作区保持原分支，未 push GitHub main。
- 线上 manifest 的全部 200 个公开源文件精确匹配，12 个 hash 固定 overlay 后共207文件；两份缺失通知源已恢复。见 github-source-recovery-20261023.md。
- 最终离线构建二进制 SHA256：`bf1684a189afba2dbb0fe2fbc418e144a7c6a2f154805210ac0f54658daca68e`。冻结构建/测试/独立review回执见 verified-candidate-build-20261023.json。
- 完整Go测试444 pass、17 skip、0 fail；其中4个相关PG套件随后在独立owned PG18/Redis8上实际执行（4套件+25子测试，0 skip/fail）。最终连接/requestId/stream race 28 pass、0 skip/fail。本地真实TTS/ffmpeg/取消链路沿用前述实际验收；其他非本次范围DB/opt-in模型skip保留记录。
- 独立源码review PASS，P1/P2均0。固定API安装器经独立review修复readiness跳转与额外unit钩子后复核通过；7项实际/run文件恢复、强制退出恢复、CAS拒绝及真实loopback HTTP验证通过。没有以mock代替PG授权/事务/并发行为。
- 已执行 `sudo -n env PYTHONDONTWRITEBYTECODE=1 python3 deploy/passport-api-hotfix.py --apply`，退出0；只替换主API固定二进制并重启 `growdesk-api.service`。当前PID3332735，`/proc/3332735/exe` SHA与新二进制一致，ready200。
- 主Web、MCP API、MCP Web及记录的worker服务元数据均与本次API切换前一致。既有TTS renderer SHA继续为 dbe56d30…27a65，未重写Nginx、unit/env、worker或数据库。
- 公网ampere健康200、baby首页200、preferences匿名401、MCP匿名401与discovery200。无真实账号登录/测试家庭写入/付费provider调用。生产核对仅无凭据健康/协议和二进制/服务元数据。

最终部署证据：api-deploy-plan.json、api-installer-recovery-tests.log、api-deploy-receipt.public.json、api-deploy-verification-20261023.json。

回滚：`sudo -n python3 deploy/passport-api-hotfix.py --rollback`。旧二进制与 prepared/最终回执保存在root私有 `/var/lib/growdesk-passport/api-hotfix-20261023`，全局安装锁与已有TTS安装器共用；遇未知后续二进制修改拒绝覆盖。LLM设置发布目录独立保留，回滚主API不会删除其设置表或替换其包。

真实设备长时连接、长回答与并发负载没有在生产做模拟，仍需真实使用观察；不把本次有限基准扩展为p95或任意文本保证。

## 已应用的运行修复（最小热修复阶段的记录）

1. `/srv/growdesk-tts/synthesize.py` 只将 `num_threads=1` 改为 `4`。固定本地模型、root 路径保护、输入字节数、有限采样值、音频字节预算和中断生成拒绝机制均保留。没有更改超时或授权设置。
2. 为实际 Nginx 的精确 Passport WebSocket location 添加脱敏 access log。仅记录时间、随机 requestId、状态、耗时、发送字节及上游计时等十个字段；不记录 URI/query、地址、认证头、设备身份或对话内容。日志位于 root 私有的 `/var/log/growdesk-passport/access.jsonl`，配置了大小/按日轮转和七份保留。
3. 安装器使用 root 私有状态目录、部署锁、固定文件哈希、逐目标重验、原子替换和首个系统变更前持久化的 prepared 回执。回滚遇到未知并发变更时拒绝覆盖。
4. 独立复核 PASS 后执行 `sudo -n python3 deploy/passport-tts-hotfix.py --apply`，退出码 0；实际 nginx `-t` 通过，仅向精确 master PID `3929907` 发送 HUP，新 worker 四个，主 API 保持 PID `1752897`、2026-10-07 启动时间和 `NRestarts=0`。

运行主 API 的二进制 SHA-256 保持 `f0bf9f85bc7e347a2aca6024bbbc846bdbe9d43c5cb710e9092e2a466c802462`。没有替换或重启 Go 主 API、MCP 服务或通知 worker，也没有数据库迁移。

| 文件 | 修改前 SHA-256 | 修改后 SHA-256 |
| --- | --- | --- |
| TTS renderer | `2d9431ff06a61ebf85eb4d85ab9cf3a44b656341895a22fe6cf307e6c7fa62a5` | `dbe56d3094a9ef2e1334e59e8af0a2e5270dea30d67e49e1ac29936226027a65` |
| growdesk nginx include | `7ca77ec2dbc61521cd8042ab2aaa50952f0fd6f88f5717c9b42cbb5df3bce7e8` | `71b2b5a8c605653fc98b0c6e9aefe5ee9ae50d588a997046659ee5c05a03c1da` |

独立 review 见 [INDEPENDENT_REVIEW.md](INDEPENDENT_REVIEW.md)，运行状态核对见 [deploy-verification.json](deploy-verification.json)。

## 真实离线复现与性能验证

同一条 167 字节合成测试文本，在私有临时目录、最小环境、只读本地模型和受限子进程中运行。四线程直接执行完整候选脚本；一、二线程对照只替换同一脚本的线程数，保留全部输入/路径/音频预算检查。旧的手写 worker 指标已作废，不能作为严格对照。

| 线程数 | 合成时间 | 加 ffmpeg 转码的时间 |
| --- | --- | --- |
| 1 | 23.226 秒 | 约 23.315 秒，超过近期日志中的 20 秒时限 |
| 2 | 14.813 秒 | 约 14.898 秒 |
| 4，重复三次 | 12.424–12.767 秒 | 约 12.510–12.853 秒 |

五次完整合成都生成有效非静音的 44.1kHz/mono/S16 WAV 和 24kHz/mono/S16 PCM。四线程首份 WAV 另经固定本地 ASR 识别，内容可懂，有少量词语偏差；这不是人工音质验收或精确转录测试。

安装之后，真实 Go 受限子进程 → Sherpa → ffmpeg 的合法非静音 PCM、取消杀进程/临时文件清理两项测试通过；新增实际模型链路的阶段日志测试也通过。没有使用生产 API、账号、数据库、环境文件、密钥、付费 AI 服务或真实推送。

这组结果覆盖一条普通短回答和顺序请求，不代表长回答、并发负载或 p95 保证。当前仍是每次加载模型、整段合成后开始下发；长回答仍可能触及原有时限。四线程使用本机四个 CPU，既有 Go 全进程单合成槽位保持不变。

证据：[校正基准报告](tts-benchmark-report.md)、[候选实测 JSON](tts-benchmark-candidate-results.json)、[安装后真实 Go TTS 验收](installed-offline-tts-acceptance.jsonl)、[真实阶段观测](installed-stage-observation.jsonl)。

## 尚未发布的 Go 连接候选

候选位于 `/tmp/growdesk-passport-fix-20261023`，基于保留发布源码；限定改动已持久化到 [source-overlay](source-overlay) 和 [candidate.patch](candidate.patch)，来源摘要见 [overlay-manifest.json](overlay-manifest.json)。

- 随机 connectionId 与服务器 requestId、严格校验的代理 requestId 关联。语音事件、TTS 总结果和本地子进程阶段日志可沿 connectionId 关联。
- 记录连接打开/关闭、持续时间、最后收发时间及受控关闭分类，不保存语音文本或认证材料。
- 认证到期立即取消旧 turn，再发送 `1008/token_expired` 关闭帧；父 context 结束发送 `1001/context_ended`。不延长 token 有效期。
- JSON、音频和 control 共用串行 writer 与 5 秒写期限；20 秒协议 Ping，Pong 或普通入站帧续期 2 分钟读期限。实际旧设备兼容性仍待验证。
- 本地 TTS 记录 Sherpa/ffmpeg 子进程耗时和输出字节。`PROCESS_EXITED` 只表示进程退出，最终 PCM 校验和完整发送结果由总 outcome 记录。
- 独立 review 指出的 peer 可冒充 `token_expired` 遥测问题已修复：所有对端 close text 均不建立本地到期原因，只有本端到期定时器可设置该状态；真实 WS 伪造 close 回归通过。

整合候选的定向 race 回归为 73 项测试/子用例通过、无失败或 skip；最后一项关闭归因修复后，连接/请求ID/流诊断专项 race 为 28 项通过、无失败或 skip。未把单元测试当作数据库授权/事务/撤销行为的真实验收。

## GitHub 检查和已完成的局部分支整合

已使用 GitHub connector 查询全部可见分支及目标提交，并执行 `git fetch origin '+refs/heads/*:refs/remotes/origin/*'`，退出码 0。目标线上 revision `ba7abcfb0ffe7253b8bff9322c15ab620a5743a8` 仍返回 GitHub 422 / No commit found；遍历全部本地远端跟踪分支也没有对应本地 TTS/两份通知源码。

远端 `main` 的 `516371a5959e11db865969cd0b2f9aa42be9bfa2` 是当前根 HEAD 的直接子提交，唯一新增提交为 Passport 确认/实时授权修复。独立分支审查确认该提交仅包含相关产品代码、测试、CI 和 review 证据；`fix/passport-confirmation-review-20261001` 的最终 tree 与它相同。

已创建隔离 worktree `/tmp/growdesk-passport-recovery-20261023`，分支 `codex/passport-recovery-20261023`，将 `origin/main` 快进合入，HEAD 为 `516371a…`。原根工作区保持在其原分支且所有未提交文件保留。没有 push 或修改 GitHub 主分支。合并回执和现有确认/并发回归结果分别见 [branch-merge.json](branch-merge.json) 与 [merged-main-tests.jsonl](merged-main-tests.jsonl)。

仍缺的精确生产构建输入是：

- `internal/backend/family_notification_content.go`，期望 SHA-256 `5827e4dd05cef86c106ac6264dd1d4d6a2b443ca0bf6fa20d07e72cc923de32c`。
- `internal/backend/family_notification_content_test.go`，期望 SHA-256 `bca77ba27917e0f5be438a04afb027556c60bf11ec02a3e52f73af65a0c321b5`。

完整构建来源共有 200 项公开源码输入，保留快照仅 198 项匹配；不能将其误作精确生产基线替换主 API。`scripts/stage-passport-hotfix.py --baseline <完整源码目录>` 会先验证全部 200 项，全部匹配后才创建候选并应用受哈希保护的源码 overlay。对旧快照的负向测试在恰好这两份文件上退出 1，未创建部署候选，见 [source-gate-negative.json](source-gate-negative.json)。

## 关键验证命令与结果

所有 Go 测试使用已缓存 Go 1.27，白名单环境，`GOPROXY=off`、`GOSUMDB=off`，无生产配置。原始 JSON 测试事件均已保存。

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 严格完整候选三次四线程 + 一/二线程对照 + 离线 ASR | 退出 0 | tts-benchmark-candidate-results.json |
| `sudo -n python3 scripts/test-passport-tts-hotfix.py` | 退出 0，五项真实文件/私有 nginx 恢复测试 | installer-recovery-tests.json |
| 私有 nginx loopback 请求带虚拟 query/header token，检查日志排除敏感字段 | 退出 0 | nginx-log-isolation.json |
| 最小热修复 `--apply` + 实际 nginx `-t` | 退出 0 | deploy-verification.json、root 私有 receipt |
| 定向 Go TTS/turn/连接测试 | 退出 0，53 项 | go-focused-tests.jsonl |
| Go race 定向整合回归 | 退出 0，73 项、无 skip | go-race-tests.jsonl |
| 最终关闭归因专项 race 回归 | 退出 0，28 项、无 skip | go-final-connection-review-tests.jsonl |
| 实际已安装 Go/Sherpa/ffmpeg 与取消清理 | 退出 0，两项、无 skip | installed-offline-tts-acceptance.jsonl |
| 实际本地模型阶段诊断 | 退出 0，一项、无 skip | installed-stage-observation.jsonl |
| 未发布 Go 候选 build / `-version` | 退出 0，不启动服务 | candidate-build.json |
| 缺失精确源码的来源 guard | 预期退出 1，负向检查通过 | source-gate-negative.json |

初期一次测试使用系统 Go 1.22 被 go.mod 拒绝，随后改用已安装的 Go 1.27；并行实现未完成时两次编译因辅助函数尚未写完而失败，整合完成后的以上测试均已实际重跑。没有忽略测试失败或跳过失败用例。

## 变更范围、回滚及待完成

- 根工作区新增安装器、脱敏 nginx 模板、安装恢复测试、来源 guard 和本任务证据；没有改写原有脏业务代码。
- 无契约、schema、迁移或账号数据变更。
- 当前最小热修复回滚：`sudo -n python3 deploy/passport-tts-hotfix.py --rollback`。状态/备份在 root 私有 `/var/lib/growdesk-passport/tts-hotfix-20261023`；回滚保留已生成日志并拒绝覆盖未知后续修改。
- 新代理日志只适用于 HUP 后新 worker 接收的连接，且 WebSocket 请求结束才落 access log；既有长连接不会立即增加新日志。
- 待完成：接收用户补充的精确生产源码、验证 200 项输入、整合 Go 候选、独立复核及相应隔离验收后再发布连接修复；长文本/并发性能和真实设备断连恢复仍需验证。
- Review 重点：已部署小修复与未发布 Go 候选的边界、未延长认证有效期、对端文本不冒充服务端关闭原因、源码 guard 不允许旧快照覆盖新能力。

## 2026-10-23 精确源码候选验证更新

后续从 `origin/codex/server-local-changes-20261022` 恢复了两份与线上 manifest SHA-256 精确匹配的通知源码；全部 200 个公开源码输入现为 200/200 匹配。候选 `/tmp/growdesk-passport-hotfix-0dwon0h6` 由 200 个基线输入和 12 个哈希固定 overlay 组成，共 207 个文件，无额外文件或 symlink。

候选使用缓存 Go 1.27 离线构建成功，二进制为 `/tmp/growdesk-passport-hotfix-0dwon0h6-build/growdesk-api`，SHA-256 `bf1684a189afba2dbb0fe2fbc418e144a7c6a2f154805210ac0f54658daca68e`。完整 `go test ./...` 为 444 pass、17 skip、0 fail；其中四个 Passport 数据库集成套件另在自有 PostgreSQL 18/Redis 8 隔离环境通过，共 4 个顶层 suite、25 个子测试，无 skip/fail。连接、requestId 和流诊断 race 回归为 28 pass、0 skip/fail。没有生产数据库/API、生产环境文件或密钥参与；未部署或替换主 API。

当前具体构建、source gate、测试回执及独立复核范围以 [verified candidate receipt](verified-candidate-build-20261023.json) 和 [exact-candidate independent review](verified-candidate-independent-review-20261023.md) 为准。本任务仍为 `IMPLEMENTED_NOT_REVIEWED`，部署状态为 `NOT_DEPLOYED`。长回答延迟、生产级并发和旧设备真实重连仍未测量。
