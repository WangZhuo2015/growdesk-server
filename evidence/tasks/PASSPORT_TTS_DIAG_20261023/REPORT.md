# AI Passport / TTS 近期日志诊断

- 任务：PASSPORT_TTS_DIAG_20261023，仅检查近期运行日志、部署配置和对应实现。
- 状态：IMPLEMENTED_NOT_REVIEWED（诊断证据已整理；没有实现修复或部署）。
- 检查截止：2026-10-23 03:33:01 UTC / 北京时间 11:33:01。
- 工作区基线：`codex/llm-feature-preferences`，HEAD `99105020eab8e786c2627ec921bad3ee2e6ccf8e`。保留原有全部未提交文件。
- 本轮改动：仅本目录的报告和脱敏日志 JSON；业务代码、数据库、运行配置和服务未修改。

## 结论与日志证据

**已确认：本次没有声音的直接故障在本地 TTS 合成阶段。** `local-sherpa` 在约 20 秒后返回 `TTS_PROVIDER_TIMEOUT`，尚未返回 PCM，也未发送音频。现有日志无法进一步区分模型初始化、推理和 ffmpeg 转换各自耗时。

**已确认：今天共有 4 条 Passport WebSocket 异常断开记录，均为 1006。** 1006 表示本端没有收到正常的 WebSocket 关闭帧，不能据此判断是设备、网络、代理还是服务端主动结束 TCP；也不能将它解释为服务端发送了 1006 关闭帧。TTS 超时后的代码只发送错误事件，不直接关闭 WebSocket，因此不能证明 TTS 超时与这 4 次断连同因。

全部时间为 2026-10-23；完整脱敏字段见 [recent-logs.sanitized.json](recent-logs.sanitized.json)。

| UTC | 北京时间 | 事件 | 含义 |
| --- | --- | --- | --- |
| 03:18:11.951 | 11:18:11.951 | `asr.final` | 识别完成；不保存识别文本 |
| 03:18:36.413 | 11:18:36.413 | `assistant.final` | AI 回复完成；距上一事件约 24.46 秒，不代表 ASR 耗时 |
| 03:18:56.451 | 11:18:56.451 | `TTS_PROVIDER_TIMEOUT` | `phase=synthesis`、`provider=local-sherpa`、`elapsedMs=20034`、`pcmBytes=0`、`sentBytes=0`、`chunks=0` |
| 03:19:28.616 | 11:19:28.616 | `stream interrupted` / 1006 | Passport WS 异常断开 |
| 03:19:46.435 | 11:19:46.435 | `stream interrupted` / 1006 | Passport WS 异常断开 |
| 03:19:46.687 | 11:19:46.687 | `stream interrupted` / 1006 | Passport WS 异常断开 |
| 03:29:48.342 | 11:29:48.342 | `stream interrupted` / 1006 | 排查期间发现的另一条异常断开 |

语音诊断日志没有 connectionId/turnId，无法把各事件严格归属于同一设备或会话；上表表达时间顺序，不证明它们属于同一连接。

## 部署事实与版本边界

- 活动服务为 `growdesk-api.service`，监听回环 `3081`，运行 `/home/ubuntu/growdesk/bin/growdesk-api`。systemd 记录启动于 2026-10-07 10:18:54 UTC、`NRestarts=0`；没有证据支持这些断连由本次服务重启造成。
- 没有单独的 Sherpa systemd 服务或长期驻留的 TTS 进程。Go API 按请求启动本地合成子进程。
- 线上二进制含 `passportTTSLocalSherpaConfiguration`、`logPassportSpeechOutcome` 等符号，当前工作树缺少对应实现；不能直接用当前较旧分支构建并覆盖主 API。
- 对应历史实现位于 `/home/ubuntu/growdesk/web-nutrition-releases/20261006/test-backend`。2026-10-20 已留存的 `MCP_REPAIR_20261020/REPORT.md:17-21` 记录该快照 200 份 manifest 源文件中 198 份与线上匹配，另外两份为通知文案。这个历史记录不是本轮重新完成的全量线上源码验证。
- 本轮重新计算 Passport WS、TTS、本地 TTS、Linux 执行器和 stream diagnostics 共 5 份快照文件的 SHA-256，均与现有 `MCP_REPAIR_20261020/go-candidate-manifest.json` 的 `baseline_sha256` 和 `candidate_sha256` 一致；并核对二进制相关符号及实际日志格式。
- `/srv/growdesk-tts/synthesize.py` 与保留发布的 `synthesize.py.final` SHA-256 相同：`2d9431ff06a61ebf85eb4d85ab9cf3a44b656341895a22fe6cf307e6c7fa62a5`。

## TTS 的确定机制与延迟风险

下述 Go 行号对应上述历史快照，不能套用于当前工作树。

1. `passport_tts_local_linux.go:217-230` 使用受限子进程执行 `/srv/growdesk-tts/venv/bin/python -I /srv/growdesk-tts/synthesize.py`；随后调用 ffmpeg。
2. 实际部署脚本 `/srv/growdesk-tts/synthesize.py:33-52` 每次重新构造 `OfflineTts`，设置 `num_threads=1`、`provider=cpu`；`:67-98` 整段生成完毕才向 stdout 写 WAV，没有向设备实时输出分句音频。
3. `passport_tts_local.go:134-179` 的同一个 deadline 覆盖子进程启动、模型初始化、整段推理和 ffmpeg 转换；`passport_tts.go:353-385` 等完整 PCM 返回后才发 `tts.start`。
4. 本次 20.034 秒的超时说明有效合成时限约 20 秒。未读取生产环境文件，因此没有断言该值来自 `GROWDESK_TTS_TIMEOUT_MS` 还是继承的公共 provider timeout。配置入口见 `passport_tts.go:42-56`，本地最大允许时限为 110 秒（`passport_tts_local.go:14-23,65-76`）。
5. `passport_tts_local.go:26,113-118` 全进程只有一个本地 TTS 槽位，第二个并发请求直接返回 `TTS_PROVIDER_BUSY`。这是额外的可用性限制；近期已保留日志未出现此错误，不能说本次命中了它。

模型重复加载和整段缓冲是已确认的设计事实；它们是延迟风险，但尚未通过阶段耗时证明哪个步骤耗尽了本次 20 秒。

## 断连排查与观测缺口

- 实际 `/etc/sing-box/nginx.d/growdesk.conf:39-49` 为 Passport WS 配置了精确路由、HTTP/1.1、Upgrade 和 `Connection upgrade`，上游是 `3081`，读写超时均为 `86400s`。当前没有证据支持仓库旧模板的 300 秒代理超时是这几次短间隔断连的原因。
- 实际 nginx 主配置 `/etc/sing-box/nginx.conf:4,39` 的 `error_log` 和 `access_log` 都指向 `/dev/null`，无法回溯这几次断开的代理错误与连接时长。
- 历史实现 `passport_ws.go:134-140` 在 token 到期时直接关闭连接，`:145-156` 设置 5 秒写超时。未发现主动 ping/pong 心跳和空闲读取超时管理。这些是需要覆盖的机制，不能仅凭 1006 认定本次触发了其中某项。
- `stream_diagnostics.go:133-144` 只有通用 requestId、分类和关闭码；语音日志没有相同关联标识，也缺少连接建立时间、token 到期关闭原因及最后一次有效收发时间。
- `passport_ws.go:402-405` 提到设备等待 60 秒、ASR+agent 限时 55 秒；TTS 随后另行执行。客户端等待、认证刷新或网络断开均需设备端日志和连接生命周期日志进一步验证，不能将注释当作当前设备固件行为的证据。
- 查询当前可用近 14 天主 API journal 时，实际只返回今天上述相关日志及一条记录上下文计数日志；没有更早的 Passport 故障历史可用于计算长期失败率。内核近 72 小时未检出 OOM/所筛网络重置类别；当前可用内存约 14 GiB、磁盘剩余约 26 GiB，未发现资源耗尽迹象。

## 建议修复顺序

1. 先从与线上匹配的来源建立修复分支和可回退产物，避免旧工作树构建覆盖已部署的 Passport 能力。
2. 对本地合成增加模型加载、推理、ffmpeg、首音频发送的阶段计时；只记录耗时、错误码和随机关联 ID。用独立合成文本、隔离流程测短句与长句，再据延迟分布设置预算；单纯延长 20 秒时限只能算临时缓解。
3. 优化模型重复加载和整段等待：评估常驻模型、分句合成及尽早发送首段音频，并保留资源边界、取消和过期 turn 保护。
4. 补连接建立/结束原因、token 到期原因、最后收发时间及跨阶段关联 ID；为 Passport 精确路由开启脱敏代理日志，不记录认证头、query token 或语音正文。配合设备端关闭原因定位 1006，再验证心跳与重连退避。
5. 独立验证合成超时、并发 busy、PTT 中断、慢设备写入、token 到期与网络闪断；不得在真实家庭或生产数据库中造测试数据。

## 验证、diff 与未完成项

- 只读命令均未访问生产数据库、账号或密钥，未调用收费外部 API，未发起模型合成或真实推送。
- 已运行并成功的检查：systemd 状态/启动时间/重启计数、监听端口、JSON journal 脱敏提取、实际 nginx 路由与日志配置读取、部署二进制符号检查、5 份源文件和实际合成脚本 SHA-256 比对。
- 证据校验退出码 0：重新按截止时间查询 journal，8 条白名单事件与保存 JSON 逐条相同；确认 4 次 1006、1 次 20034ms 零发送 TTS 超时，JSON 字段白名单与文件空白检查通过。这是证据完整性检查，不是功能测试。
- 未运行自动化业务测试或模型基准：本轮只诊断日志，没有实现代码变更，也没有用 mock 声称验证语音、权限、事务或并发。
- 可审阅 diff 范围：`evidence/tasks/PASSPORT_TTS_DIAG_20261023/`，新增本报告和脱敏日志。无契约/schema/迁移变更，无服务重启或发布。
- 独立 diff 文件：`/tmp/growdesk-passport-tts-diag-20261023.patch`，只含本轮新增报告与脱敏 JSON。
- 仍未解决：合成内部阶段耗时；4 次 1006 的准确关闭来源；长期故障频率；设备端日志与固件等待/刷新行为。
- Review 重点：时间线不等于同连接因果关系；历史源码 provenance 的验证边界；TTS 超时与 WebSocket 断开需要分别验收。
