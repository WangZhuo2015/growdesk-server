# 家庭实测及模型设置权限

IMPLEMENTED_NOT_REVIEWED

工作区基线为 growdesk-server b441ace 及相邻 baby_panel_for_cecilia 4cce024c，保留既有改动。在[家庭管理任务](../FAMILY_MANAGEMENT_20261221/REPORT.md)基础上追加实现，未发布、未改真实账号或迁移数据。

## 实现范围

- [Web 界面差异](web-ui.patch) 覆盖手机导航、桌面导航、设置页及聊天控件。仅在身份已恢复且 username 严格等于 wangzhuo 时显示。其他人手工打开设置页仍可使用外观、家庭管理和通知，聊天不依赖模型设置加载。
- [Web 接口差异](web-api.patch) 使用服务端验证后的身份，限制模型偏好、ChatGPT 连接管理和旧后端目录，拒绝在推理请求中传入临时模型覆盖。维持普通用户的已有推理偏好，不共享他人配置或凭证。
- [服务端差异](server.patch) 同步限制 Go 和 TypeScript 的偏好 PUT，补充合约 403。保留用户本人偏好的内部读取路径以支持推理。用户名按字面精确相等比较，昵称、家庭角色、请求体和请求头不能授权。补丁已分别在对应仓库做反向应用检查，仅供审阅。
- 未登录实际 wangzhuo 账号，未请求真实模型或推送。发布时需覆盖 Web、实际提供模型偏好接口的 Go 服务及任何仍使用的备用服务。现有部署模板支持单独的 AI 设置服务，仅更新 Web 不足以覆盖所有入口。

## 实测

[浏览器复跑步骤](BROWSER.md)和[最终结果](browser-results.txt)记录了真实 Chromium、Web 3089、未替换授权逻辑的 Go 进程和独立 PostgreSQL、Redis 联调。Web 副本仅使用测试模板，dev_test.db 供旧 Web 测试框架自身初始化与清理。业务请求经 GrowDesk 代理。测试完成后检查临时容器已全部清除。

- 两个新 test_ 账号从注册表单进入建档页，均能打开家庭管理并看到创建及邀请按钮。实际完成加入、角色交接、退出至零家庭、创建、改名、切换、移除及刷新回退。最后管理员退出返回预期 409。
- 两账号请求 Web 偏好 GET/PUT、ChatGPT GET/POST 均返回 403。旧 backends 在 Go 代理模式下由现有路由白名单阻断为 501。另一个 test_ 账号直接提交偏好 PUT，low 和 max 均返回 403，读回仍为空。
- 375 和 1440 像素宽度无设置导航和模型控件。[手机直达设置页截图](test-settings.png)左下角为 Next 开发工具标记。额外 Chromium 组件测试 7/7，含 320、390、1280 像素宽度与聊天就绪。
- Web 模型相关单测 85/85，与两组家庭测试合跑共 159/159。Web 全仓 tsc --noEmit --incremental false 通过。两仓 git diff --check 通过。
- go test ./internal/backend -count=1 通过。单独执行 go-domain-integration.py 的 llm_preferences 场景通过。go-llm-preferences-integration.py 使用家庭测试同款临时 PostgreSQL 18.6 与 Redis 7 容器，编译时仅将指定用户名常量替换为随机 test_ 用户。实际 HTTP 并发保存 5 类偏好、重启读回、普通用户拒绝均通过。未给正式构建添加测试例外。
- TypeScript 服务端 tests/integration/llm-preferences.test.ts 在隔离 PostgreSQL 通过。验证普通账号写入 403，正向存储并发、更新和重启回读使用真实服务层。原工作区 npm run backend:typecheck 因既有 Prisma 生成客户端缺少疫苗字段失败，临时副本从当前 schema 重新生成后检查通过，原工作区生成物保持不变。
