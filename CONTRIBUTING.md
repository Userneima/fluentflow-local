# Contributing

欢迎提交问题报告、讨论和代码 Pull Request。本仓库是 FluentFlow Local 的独立开发源；请在这里实现和评审本地版行为。

请附上可复现步骤与环境信息，但不要提交用户媒体、转录、笔记、数据库、`.env`、访问令牌或私有运行记录。

日常提交前跑 `npm run check:changed`，已提交的分支可用 `npm run check:changed -- --base origin/main`。高风险行为要有回归测试，纯文案、布局和简单转接优先验证实际效果。选测范围、安装脚本专项检查和隔离启动见 [维护手册](docs/04-维护手册.md)。版本号只改 `VERSION` 文件，`package.json` 的 `version` 要与它一致。
