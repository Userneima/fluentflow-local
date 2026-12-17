# 笔记导出到 Notion 和 Obsidian

王愉超（2026-12-17）：「导出到 Notion 和 Obsidian 也参考去做。」背景见 `docs/评测/2026-12-17-同类开源项目对比.md`。

- 参考：`~/Projects/video-notes-refs-视频笔记同类开源参考/video-to-notes`（Notion 发布：data source、标签列、页面结构；Obsidian：写进库文件夹、frontmatter、附件）。我们现在的飞书导出见 `backend/core/feishu_note.py`、`feishu_sync.py`、`lark_cli_exporter.py`（以本人身份导出、交给用户的 agent）。
- 产品原则（AGENTS.md）：拿到就能用，不要求用户自己建 Key 或改文件。Obsidian 优先自动找到本机的库（Obsidian 自己的配置里列着库的位置），写成带截图的 Markdown。Notion 优先走用户 agent 自带的 Notion 连接（像飞书交给 agent 那样）；必须要 Notion Token 的路径做成可选，并把「需要用户自己做什么」写进 `docs/01-待办.md`。
- 范围：导出逻辑放 `backend/core`，页面上的导出入口、设置项、MCP 工具和 `/agent/v1` 各加对应入口；截图、时间点链接、笔记版本要和飞书导出一样完整。
- 对外接口：笔记页的导出菜单多出 Notion、Obsidian；agent 能用工具导出。
- 验收命令：`npm run check:changed`；在临时的 Obsidian 库里导出一份带截图的真实笔记副本，打开检查图片和链接；Notion 导出用王愉超已连接的 Notion 写一页到私人草稿（只写到新建的私人页面，不碰已有页面），截图核对。
- 不能碰：飞书导出现有行为；用户数据。
- 依赖：「上手更容易」也可能改设置页，推送前 rebase 并解决冲突。
- 谁审：推送时的 Codex 推送审查；界面改动附截图给主对话验收。

## 结果

- 用了几个 session：1 个子会话（上下文压缩过一次），没有并行。
- 被打回几次：交付推送审查的结果见交付记录；推送前自查打回 1 次：Notion 连接回的页面网址是 `app.notion.com`，记录网址的校验只认 `notion.so`，实测才发现，已修并补测试。
- 合并后又修了什么：无（交付时）。
- 卡本身要改的地方：卡写「笔记页的导出菜单多出 Notion、Obsidian」，但决策 6.33 早把网页上的导出菜单去掉了，卡和已定决策冲突，按卡做成有限放宽并挂进「等用户定」；下次写卡前先查现状。验收写「临时 Obsidian 库……打开检查」，但在真 Obsidian 里打开临时库会把它加进主人的库列表，改用渲染图核对；测试副本里旧任务只读，导出要在副本环境里直接调函数，卡里可以写明。
