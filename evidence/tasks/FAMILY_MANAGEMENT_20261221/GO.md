# 家庭管理 Go HTTP 集成测试

IMPLEMENTED_NOT_REVIEWED

本次仅新增 `scripts/go-family-management-integration.py` 和本证据。基线为
`codex/logic-review-20261213` 的 `b441ace` 及当前已有工作区改动。未修改 Go 业务代码。

复跑命令

```bash
work=$(mktemp -d /tmp/test_family_XXXXXX)
go build -o "$work/api" ./cmd/growdesk-api &&
python3 -B scripts/go-family-management-integration.py --binary "$work/api"
```

使用 Go 1.27.0，在本地 Docker 随机回环端口创建独享的 PostgreSQL 18.6 和 Redis 7。
沿用 `scripts/go-integration.py` 的环境清理、独占容器标签和数据库检查，应用当前工作区全部迁移。
服务以 test 模式启用回环 host、非默认端口、test_ 数据库和非超级用户角色校验。
注册两个 test_ 账号，不访问生产、外部 API、推送或旧 Web。测试后按 owner 清理容器并复查无残留。

实测退出码 0，输出如下。

```text
PASS registration creates separate families with admin and no babies
PASS invitation, role changes, last admin protection, exit to zero families
PASS create family from zero and rename
PASS baby access isolation, last baby admin, removal, rejoin and self-exit
```

零家庭状态通过家庭管理员转交和本人退出产生。角色修改按当前契约仅允许 admin 和 member，
尝试设置 viewer 返回 400。实际请求验证了单次邀请码、跨家庭拒绝、家庭管理员未授权宝宝时无权访问、
最后一个宝宝管理员无法退出或被移除、移除并重新加入后原宝宝授权未恢复。未验证生产账号或浏览器交互。
