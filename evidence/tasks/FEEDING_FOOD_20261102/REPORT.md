# 奶量与常吃菜发布结果

实现登记：**IMPLEMENTED_NOT_REVIEWED**。独立 Luna Max 有界 review 提出的事项均已修复复核，未自行标记整个产品 ACCEPTED。合并与部署是单独核验的状态。

- Web [PR #28](https://github.com/WangZhuo2015/baby_panel_for_cecilia/pull/28) 已合入 main。
  合并提交 `ca385c8216e6a7a4581aaf0d8e95c74bc66923c3`，功能提交 `1ade736fd01b6d7f27e62aebadd130d024aabb16`。
- 奶量按钮每次增减 5 ml；保留历史非整五和零值。新增九类常吃菜、鳕鱼等鱼虾肉禽品种，支持同餐跨类多选、独立克数和自定义类别。
- 保留线上滚轮/克数和旧记录；修复旧多组件及未知菜名丢失、异步目录错选、容量边界和克数输入边界。
- 完整类型检查、42/42 定向回归、实际 React 表单浏览器测试、干净 main 和独立线上基线候选的完整 Next webpack 构建均通过。
- 冻结包先在独立 127.0.0.2:3089 用虚拟配置做实际 standalone 启动，页面 200，匿名 food API 401。无数据库、外部计费和真实家庭写入。

部署状态：**APPLIED / verified**。目录 `/home/ubuntu/growdesk/feeding-food-releases/20261102-d0912afb57c0`；Build ID `CcQtjDhwetuofUs6k5H60`。新 Web PID `1382323`。只新增本任务 ExecStart drop-in 并重启 baby-panel。六个 API/MCP/日报/TTS/语音服务 PID 前后完全相同；无数据库迁移。

公网 `https://baby.zwang.fun` 的辅食、喂养、设置页面均 200；两个匿名业务 API 保持 401。页面引用的 30 个静态脚本与冻结包逐项哈希一致，已能检测到新常吃菜分类和鳕鱼代码。七个发布源码 donor 与合并后的 main 精确匹配。未登录真实账号验证，不将匿名检查冒充真实家庭流程验收。

详见 `delivery.json`、`deployment-receipt.public.json`、`public-deployment-check.json`、`release-manifest.public.json`。源码 diff、独立 review、构建日志和必要隔离测试证据已随 PR 提交在 Web `evidence/tasks/FEEDING_FOOD_20261102/`。

原 Web 和服务端大量既有未提交文件均保留；本次在独立功能 worktree 完成。现网公开源码与 main 先前有差异，发布包以已部署公开源码清单为基线叠加本任务 donor，没有回退其他线上功能。冻结包和测试不包含生产环境文件、私有 profile、密钥、数据库、上传或备份。

发布审计曾阻止绝对依赖链接和不完整的 webpack 运行时，均在生产切换前修正并通过隔离启动；自动审批拒绝了目录级安全规则放宽，该方案未执行。最终仅对两个已在旧发布清单的 SDK 源码文件做精确路径及哈希例外，未知/篡改文件仍拒绝。没有绕过审批部署被拒方案。

回滚：使用已提交的 `scripts/deploy-feeding-food.py rollback`。它验证本任务 receipt、文件和 drop-in 哈希，只恢复旧 Web launcher，不删除任何业务数据或其他配置。
