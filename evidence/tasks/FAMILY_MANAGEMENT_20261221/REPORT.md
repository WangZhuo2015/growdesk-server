# Web 家庭管理

IMPLEMENTED_NOT_REVIEWED

工作区基线为 growdesk-server b441ace、相邻 baby_panel_for_cecilia 4cce024c，均有既存未提交修改。未切分支、未部署、未操作真实账号或读取生产配置。

## 改动

- [Web 补丁](web.patch) 收录 18 个文件的任务改动，以开工时工作区为基线，在 Web 仓库执行 `git apply --reverse --check` 通过。仅供审阅，工作区已包含这些修改。
- 家庭管理入口覆盖设置、桌面导航、首页无宝宝状态和建档页。没有家庭时可以创建或输入邀请码加入。已有家庭时可新增、切换、改名、邀请、调整管理员、移除和退出。允许宝宝管理员单独指定其他合资格的宝宝管理员以便交接。
- 选择按账号在当前浏览器保存，刷新时与登录会话返回的可访问范围求交。切换家庭时清空旧记录及成员，空家庭不借用另一家庭的宝宝。多家庭建档仍要求显式选择归属。
- GrowDesk Web 代理增加 POST/PATCH /api/family 和 PATCH/DELETE /api/family/members，保留会话、来源校验及 Go 端鉴权。旧 SQLite 模式未新增写入口。邀请码输入兼容 12 位，建档完成后没有邀请码时引导去家庭管理。
- 服务端新增 [Go 测试](../../../scripts/go-family-management-integration.py)，没有改动服务端业务代码、数据库或授权协议。

## 验证

[隔离 Go 真实 HTTP 测试](GO.md) 四组通过。Web 仓库以下命令均以 0 退出。单元测试 114 通过，0 失败、0 跳过，写入检查覆盖 18 条业务路由。

```bash
node_modules/.bin/tsc --noEmit --incremental false
node scripts/check-production-writers.mjs
node_modules/.bin/tsx --env-file=.env.test --test --test-concurrency=1 tests/unit/{growdesk-family-baby-members,growdesk-family-push-parity,growdesk-integration-repair,growdesk-family-store,growdesk-store-integration,growdesk-identity-regressions,web-review-regressions,growdesk-food-store-scope}.test.ts
```

[浏览器联调复跑步骤](BROWSER.md) 使用本机临时副本、虚拟测试配置、3089、独立 Go 进程和随机端口 PostgreSQL/Redis。测试脚本的 dev_test.db 仅用于旧 Web 测试框架迁移、静态种子和清理。家庭操作全程走真实 Go 服务。首次 Playwright 默认浏览器版本缺失，显式指定本机已有 Chromium 后通过，扩充场景后重跑亦通过，最终 1/1、退出码 0。

两个 test_ 账号通过 Web 注册接口创建。375 像素宽页面实测生成及使用一次性邀请码、最后一位家庭管理员退出被拒并显示中文提示、管理员交接、退出至零家庭、从建档页进入家庭创建、改名、切换及刷新、管理员降级、移除后权限回退和已有家庭时追加创建。最后管理员返回的 409 符合预期。联调结束后测试容器清理复查通过。

浏览器场景没有操作真实用户，也未覆盖所有移动设备或实际推送。未验证所述两个线上账号的家庭关联状态。生产发布与独立 review 仍待单独执行。
