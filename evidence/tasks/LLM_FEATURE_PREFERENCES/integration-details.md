# 隔离集成执行细节

所有 runner 使用仓库 scripts/go-integration.py 的 OwnedEnvironment，创建仅绑定 127.0.0.1 的 PostgreSQL 18 / Redis 8 容器、随机凭据与端口。角色 test_runner 是 NOSUPERUSER/NOCREATEDB/NOCREATEROLE，主库 test_growdesk_integration；manifest 权限600，路径位于私有 /tmp/growdesk-integration-*。所有26个迁移先应用到新库。最终清理本次容器和manifest，不触碰既有服务/数据。

## Preferences

执行命令：`python3 /tmp/growdesk-llm-server-final-owned-pg-test.py`。不含凭据的原 runner 保存为 [owned-preferences-runner.py](owned-preferences-runner.py)，可从仓库根运行该证据副本。它启动 owned 环境后运行：

```bash
node --import tsx --test tests/integration/llm-preferences.test.ts
```

结果1/1，0fail/skip，见 preferences-integration.log。恢复用例是关闭 app/database context 后重建；不是模拟整机重启或启动第二个 Node OS process。

## Go/TS 对照与原子 claim

```bash
go build -o /tmp/growdesk-llm-server-final-api ./cmd/growdesk-api
python3 scripts/go-domain-integration.py \
  --binary /tmp/growdesk-llm-server-final-api --reference \
  --report /tmp/growdesk-llm-server-final-go-domain.json
```

PASS：77 response/state observations，每个 runtime 113 HTTP assertions。保存 [go-ts-differential.log](go-ts-differential.log) 和 [go-ts-differential.json](go-ts-differential.json)。这不是整个后端 parity 声明。包含 per-user preferences、不同feature并发保存、Go/TS相互读回，以及同一 stable message 的 claim 竞争/跨runtime重放：恰好一个 created=true，其他false，数据库只一行。

## Web sessions

精确命令：`python3 /tmp/growdesk-llm-server-final-session12-runner.py`，返回0，12/12、0失败/跳过。使用同样的 owned manifest 和真实 PostgreSQL 执行 `tests/integration/web-ai-session-regression.test.ts`。该套件覆盖session隔离、同scope查询、history、并发append和created receipt。最终日志见 session-regression.log，runner见 owned-session-runner.py。

## Schema drift 对照

命令：`python3 /tmp/growdesk-llm-server-final-drift-baseline.py`，原脚本保存为 [owned-schema-drift-runner.py](owned-schema-drift-runner.py)。它用 git archive HEAD 导出 prisma/schema.prisma 和 prisma/migrations；current/HEAD 分别重放迁移到同一owned PG18内不同的shadow DB，然后执行：

```bash
npx prisma migrate diff --from-migrations <current-or-HEAD-migrations> \
  --to-schema <current-or-HEAD-schema> --exit-code --config <private-test-config>
```

两个真实退出码都是2。33张 changed tables 的规范化diff完全相同，llm_preferences未出现，证明旧漂移在任务前HEAD已经存在。wrapper也返回2，没有改为0。日志和两个raw diff均已保存；这是已知失败项，不计作通过。测试临时配置含随机测试连接，仅保存在私有/tmp路径且测试后删除，证据副本没有凭据。
