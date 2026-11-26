---
name: agent-docs-init
description: 给一个新项目（或还没有 AGENTS.md 文档体系的项目）初始化 agent 分级文档体系：AGENTS.md 路由、docs/state 状态、维护协议、handoff 技能、本地文档仓库 .agentdocs.git 与 hooks；也用于把已有项目升级到新版 agent-docs。用户说"初始化文档体系 / agent 文档 / 像别的项目那样的 agent 文档 / 升级 agent-docs"时使用。
compatibility: 需要 Python 3.9+ 和 git；任何支持 Agent Skills（SKILL.md）的 harness 都能用。
metadata:
  version: "0.4.1"
---

# agent-docs-init

下文的 `<skill>` 指**本 SKILL.md 所在的目录**（harness 加载技能时会告诉你它的路径）。
工具本体是 `<skill>/scripts/agentdocs.py`，只用标准库；项目骨架模板在 `<skill>/assets/project/`。
命令里的 `python` 不可用时换成 `python3`；路径有空格要加引号。

## 新项目

1. 确认当前目录是项目根目录；`git status` 看一眼。已有 AGENTS.md / CLAUDE.md 时先读它们，init 不会覆盖已有文件，需要手动合并
2. 运行 `python "<skill>/scripts/agentdocs.py" -C . init --name 项目名`
   - 它会：生成骨架、把工具复制到 `.agents/agentdocs/`、往 .gitignore 加文档路径、`git rm --cached` 已跟踪的文档（本地保留）、建 `.agentdocs.git`、装 hooks、做第一次快照
   - 规则本身写在 AGENTS.md 里，任何 harness 都读得到；hooks 是额外的守护（`harnesses` 子命令列出支持哪些，git pre-commit 对所有工具都生效）
3. 问用户 2–4 个问题补全项目专属内容：项目一句话、硬约束（只读目录、隐私、语言）、交付前验证命令（单测 / 自检 / 构建 / 冒烟）、文档分区（design / spec / prompts…），然后改 AGENTS.md 的路由表和 §3，按需新建 `docs/<区>/INDEX.md`
4. 跑 `python .agents/agentdocs/agentdocs.py snapshot -m "init 补全"`，通过后汇报。不 commit 主仓库，除非用户要求
5. 提醒用户：新 hooks 要新开会话才生效

## 升级已有项目

`python "<skill>/scripts/agentdocs.py" -C 项目根目录 sync`：复制新版工具、重装 hooks、补 .gitignore，再校验 + 快照。幂等，可以反复跑。
项目里的副本比本技能新时不会被覆盖（会提示先更新技能）。

## 把本技能装到别的 harness

`python "<skill>/scripts/agentdocs.py" install-skill --list` 看可选目标；`--to all` 全装，`--dir <目录>` 装到列表外的技能目录。

## 项目里的日常命令（用副本）

`python .agents/agentdocs/agentdocs.py check | snapshot -m 说明 | log [路径] | restore 路径 [版本] | install-hooks [--only claude,antigravity,git]`
