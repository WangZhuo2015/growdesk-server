# 统一设置页面 — 2026-10-23

实现登记：IMPLEMENTED_NOT_REVIEWED；独立定向review已通过，不登记正式ACCEPTED。运行状态：固定Web包已发布，公网/settings为200。

用户要求把LLM配置移出聊天二级菜单，统一放到直接可达的设置页。

- 新页面 `/settings`。桌面主导航在首页后显示“设置”，手机底栏新增“设置”，均一键进入，不经过菜单。
- 聊天来源/模型、ChatGPT账号、每日日报、育儿建议、记录解析、营养识别、生长与医疗OCR、语音整理全部直接展示，无details折叠。
- 聊天弹窗仅显示当前模型和“模型设置”链接；点击关闭弹窗并跳转 `/settings#ai-models`。
- 页面直接访问时自行恢复身份；未登录给出登录入口并禁用编辑。已有按用户/功能持久化、目录缓存、后台刷新、晚到响应与latest-wins保存逻辑保留。
- 外观切换与家庭/通知/Passport入口也在同页。没有新增backend/API/schema迁移。

## 验证

- 三项文件中的组件浏览器检查5/5通过，含缓存/保存竞争/账号隔离、settings直开身份恢复、compact关闭回调、320/390/1280主导航与触控尺寸。最终未登录文案修复后的页面相关4/4通过，导航源未变。
- 最终Next build及其全量TypeScript检查exit0。独立源码review无P1/P2；唯一未登录误报刷新失败文案已修复。
- 最终脱离构建目录的真实Next + owned PG18/Redis8 + 两Go进程：真实BFF身份、偏好并发和隔离、页面直开、全部展开、真实UI保存/刷新恢复、双端导航、Web重启持久化和sidecar故障拒绝回退全部通过。外部provider仅loopback stub，测试身份test_，owned资源清理完毕。
- 真页面截图位于/tmp/growdesk-unified-settings-screenshots-20261023/settings-{320,390,1280}.png；父已目检390/1280。完整页面截图中固定导航的位置反映截屏时滚动位置，实际界面固定在视口边缘。
- 固定Web发布器11/11实际/run文件及loopback恢复测试通过；包含no-replace、prepared恢复、payload改动拒绝、运行cache/data例外、未知文件保留和健康失败自动回滚。
- 部署器独立终审确认旧启动钩子、prepared payload和Conflicts三项修复后无剩余阻断。

## 发布边界与回滚

只切换baby-panel.service；主API PID3332735、MCP API1154404、MCP Web1154407保持不变。新Web PID3531828，当前active。新91配置清除过时的旧.next拷贝钩子，使用已准备好的独立包；旧90配置与旧LLM包均保留。新包保留app owner/mode，不把运行cache/data目录设为只读。

包：/home/ubuntu/growdesk/unified-settings-releases/20261023。源码与4585文件/4内部链接的产物哈希分别见source-manifest.json、artifact-manifest.json。只有六个UI源码donor，另三项测试；其余687条基线来源经逐项哈希确认，没有发布其他dirty改动。

公开核对/settings与首页200，preferences匿名401，MCP匿名401/discovery200，3个JS文件与新包SHA一致。生产仅做无凭据健康/协议和公开静态资源核对，没有用真实账号测试或写入真实家庭。见public-smoke.json和deploy-receipt.public.json。

root私有状态：/var/lib/growdesk-unified-settings/20261023。回滚：sudo -n python3 -B deploy/unified-settings-web.py rollback。仅移除散列匹配的本轮91并恢复旧Web入口，不删除模型选择或其他业务数据。
