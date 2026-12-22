# agent-docs · Agent 入口

本项目是工具本身；它自己的文档正常进 git，不用 agent-docs 管理（不要对本目录跑 init）。

- 用法、守护分层、新增 harness 的步骤：[docs/REFERENCE.md](docs/REFERENCE.md)；README 只放对外介绍，里面的数字要有实测依据
- 技能包：`skills/agent-docs-init/`（自包含，整体复制到任意 harness 的技能目录即可用）
  - 代码：`scripts/agentdocs.py`（单文件，会被复制进各项目，只能用标准库）；根目录 `agentdocs.py` 只是转发的兼容入口
  - 模板：`assets/project/**.tmpl`（init 生成的骨架，占位符 `{{name}}` `{{today}}` `{{tool}}`）
  - `SKILL.md` 不是模板，不能写死绝对路径；`metadata.version` 要和代码里的 `VERSION` 一致
- 已知使用者（本机路径）：见 `AGENTS.local.md`（不进 git；没有就问用户）

## 规则

- 改了 `agentdocs.py` 必须跑 `python -m unittest discover -s tests`，全过才算完成；新增 harness 要加测试
- 对外兼容：已装在各项目里的 hook 命令不能直接失效。改命令格式时保留旧子命令作别名，再用 `sync` 升级各项目
- 改完本体后，问用户要不要对各使用者项目跑 `sync`；不要自己去改别的项目
- 不主动 commit / push；用户要求时再做
- 和用户交流用中文
