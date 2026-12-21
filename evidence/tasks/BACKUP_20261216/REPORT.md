# GrowDesk 本机备份与告警 · 2026-12-16

IMPLEMENTED_NOT_REVIEWED

按用户所选 1、2、4 实施。新增 deploy/backup/，未修改应用、旧 SQLite 定时任务或业务数据。服务已在本机启用，独立复核待完成。

| 北京时间 | 定时器 | 任务 |
|---|---|---|
| 每日 03:15 | growdesk-backup-postgres.timer | 在现有 PostgreSQL 18 容器内对 growdesk 执行全库 pg_dump -Fc，完整解析归档 |
| 每小时 25 分 | growdesk-backup-minio.timer | 只读列举整个私有桶，下载新增和变化对象，按 SHA-256 去重，每份清单独立保留对象键、元数据和文件指纹 |
| 每日 04:00 | growdesk-backup-verify.timer | 核对快照索引、时效、清单和文件哈希，解析最新数据库归档，回读全桶并核对有效附件 |

运行脚本为 /usr/local/libexec/growdesk-backup.py，单元在 /etc/systemd/system，minio 和 verify 实例由 credentials.conf 加载本机现有 MinIO 管理凭据，脚本只调用列举和读取接口。备份目录 /var/backups/growdesk 为 root:root 0700，位于系统盘。postgres 下按 UTC 时间存放 growdesk.dump，minio 下的 manifest.json 通过 sha256 引用 objects 下对应文件。恢复时需使用同一时间附近的清单并核对数据库有效引用，避免复活已删除的数据。两个服务独立取快照，不具备跨服务原子性。

## 首次验证

- 三个计时器已启用。数据库生成两份 4,858,082 字节的归档，目录包含 72 个 TABLE DATA 条目和 attachments 表。pg_restore 输出至 /dev/null，无数据库写入。未做整库还原演练。
- MinIO 当前未启用桶版本控制。三次快照读取对象数为 10、0、0。十个键对应两个不同内容指纹，九条就医附件在原数据库中内容指纹相同。全部文件逐项通过大小和 SHA-256 对账。已有三个缺失附件只登记键与哈希组合的指纹，后续出现新缺失会报警。已知缺失不计作成功恢复。
- 五项隔离测试通过，覆盖内容损坏、已知缺失范围、快照缺失、历史目录删除、清单篡改。专用 selftest 故障实例触发 OnFailure，核对 daemon.alert 和告警文件，随后清理测试标记。自测未向真实终端广播。
- 查看 journalctl -t growdesk-backup 或 journalctl -u growdesk-backup@verify.service。失败时通知在线终端，/var/lib/growdesk-backup-alerts 保留各任务故障标记并在登录时提示，同一任务成功后清除。未连接外部消息渠道。主机断电时本机无法发出通知。
- 不自动删除历史快照，不异地上传。剩余空间低于 2 GiB 时备份拒绝开始并告警。备份包含敏感数据，不把备份、密钥或对象清单提交到 Git。
- 若需停用，使用 systemctl disable --now growdesk-backup-postgres.timer growdesk-backup-minio.timer growdesk-backup-verify.timer。保留所有备份与恢复所需配置。
