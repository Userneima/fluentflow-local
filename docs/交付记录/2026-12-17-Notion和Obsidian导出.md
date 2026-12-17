# 笔记导出到 Obsidian 和 Notion

T3 主对话开的子对话（worktree `t3/notion-obsidian-export`，基线 `4c6eba4e`），做任务卡 [2026-12-17-Notion和Obsidian导出](../任务卡/2026-12-17-Notion和Obsidian导出.md)。为什么这么做见决策 6.143。

## 交付单

- 改了什么：
  - Obsidian：`backend/core/obsidian_export.py` 从 Obsidian 的库列表找库（只有一个直接用；几个时拒绝码 `choose_vault`，选过记进偏好 `obsidian_vault`），写 `FluentFlow/<标题>.md` 和 `FluentFlow/附件/<任务>/` 下的截图，带属性；再导出写回同一个文件，库里改过的先存历史版本。
  - Notion：`backend/core/notion_export.py` 写 Notion 风格的页面稿文件和截图清单，告诉 agent 上传、建页、回报网址；`record` 记网址（notion.so、app.notion.com、*.notion.site）。
  - 入口：页面路由 `backend/routers/local_note_export.py`（`GET /obsidian/vaults`、`POST /jobs/{id}/export-obsidian`）；`/agent/v1` 的导出和 MCP `export_result` 加 `obsidian`、`notion`；`update_settings` 加 `obsidian_vault`；笔记栏「导出」菜单 `frontend/src/routes/editor-export.jsx`；设置页「产出和同步 → Obsidian 库」。
  - 文档：README「导出到 Obsidian 和 Notion」、更新记录、维护手册（`FLUENTFLOW_OBSIDIAN_CONFIG`）、`where-things-are-decided.md`、skill 的 `references/notes.md`、决策 6.143 和现状、待办三条。
- 没做（写进待办）：Notion 的 Token 直连（要用户自己建 integration）；Notion 把裸网址连后面的中文一起变成链接；笔记栏加回「导出」是对 6.33 的有限放宽，挂在「等用户定」。
- 段落时间点按 6.37 不插，只带任务页链接。

## 验收

```bash
npm run check:changed -- --base 4c6eba4e
```

结果：Ruff `All checks passed!`；eslint `0 errors, 5 warnings`（都在没改的文件里，基线就有）；前端 `Test Files 65 passed`、`Tests 733 passed`；临时构建通过；选出的 pytest `891 passed`。新加的测试：`tests/test_note_export_obsidian_notion.py`（12 条）、`frontend/src/routes/editor-export.test.jsx`（6 条）、`settings.local.test.jsx` 的选库一条。

实测（真实任务库的副本，`scripts/prepare_test_copy.py --fake --port 8017`，`FLUENTFLOW_OBSIDIAN_CONFIG` 指向只列一个临时库的文件）：

- 副本服务按规矩拒绝改副本里的旧任务（`test_copy`），所以导出在同一套副本环境里直接调 `obsidian_export.export` 和 `notion_export.package`。任务 9671e7a7（7 张截图）写进临时库：7 张图的相对路径都对得上文件，渲染图 `obsidian-note.png` 里图文齐全。没在真 Obsidian 里打开临时库：打开会把它加进主人的库列表。
- Notion：用主人连着的 Notion 上传 7 张截图、按页面稿建了一页私人草稿（新建页，没碰已有页面），读回核对 7 张图都在原位，标题、列表、代码块、页脚链接都对；Notion 回的网址是 `app.notion.com`，原来的校验不认，已修并加了测试。
- 界面：副本服务上笔记栏菜单在 1440 和 1024 两档、设置页 Obsidian 库一行，截图都在主检出 `private/测试记录/2026-12-17-Notion和Obsidian导出/`。

## 推送审查

`PUSH_REVIEW=deliver git push` 拦了三轮，修法记在决策 6.143 的「推送审查后补」几条，每条都有测试。审查顺带让人看到几个原有接口在局域网模式下没令牌也能读（偏好、笔记规矩、学习主题、模型用量），单独一次提交修了，并加了列出所有接口的守卫测试（决策 8.42）。第四次推送按审查钩子的轮数上限放行，最后一次提交（保留用户在库里标注过的截图、导出串行）没再审；上一轮余下没修的两条 P2：设置页显示的库可能和 agent 存的不一致（已记待办），Notion 回填网址时的笔记指纹按回填时刻算（只用于比对，没改）。

推送后每轮的验收：`npm run check:changed`（含 `--base` 到合并基线）全过；`tests/test_note_export_obsidian_notion.py` 21 条通过。
