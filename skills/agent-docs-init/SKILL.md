---
name: agent-docs-init
description: 给一个新项目（或还没有 AGENTS.md 文档体系的项目）初始化 agent 分级文档体系：AGENTS.md 路由、docs/state 状态、维护协议、handoff 技能、本地文档仓库 .agentdocs.git 与 hooks；也用于把已有项目升级到新版 agent-docs、让私有仓库的文档随代码提交、关闭或移除它的 hooks。用户说"初始化文档体系 / agent 文档 / 像别的项目那样的 agent 文档 / 升级 agent-docs / 关掉 agent-docs 的 hooks"时使用。
license: MIT
compatibility: 需要 Python 3.9+ 和 git；任何支持 Agent Skills（SKILL.md）的 harness 都能用。
metadata:
  version: "0.6.0"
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
3. 问用户 2–4 个问题补全项目专属内容：项目一句话、硬约束（只读目录、隐私、语言）、交付前验证命令（单测 / 自检 / 构建 / 冒烟）、文档分区（design / spec / prompts…），然后改 AGENTS.md 的路由表和 §3，按需新建 `docs/<区>/INDEX.md`；用户在问答里拍板的事追加到 `docs/state/decisions.md`，STATE.md 的「下一步」写成能直接动手的样子
   - 先自己看代码 / README / 包配置推断，能推断的给出默认值让用户确认，不要从零问
4. 跑 `python .agents/agentdocs/agentdocs.py snapshot -m "init 补全"`，通过后汇报。不 commit 主仓库，除非用户要求
5. 仓库是**私有**的、且用户希望文档随代码提交（比如要在云端会话里用）：跑 `python .agents/agentdocs/agentdocs.py track-docs on`。公开仓库不要开
6. 提醒用户：新 hooks 要新开会话才生效；装了 Codex hook 的（`.codex/hooks.json`），要在 Codex 里把项目设为受信任并运行 `/hooks` 信任 agent-docs 的 3 个 hook，否则 Codex 不执行

## 升级已有项目

`python "<skill>/scripts/agentdocs.py" -C 项目根目录 sync`：复制新版工具、重装 hooks（关掉过或手动删过的不装回来）、补 .gitignore，再校验 + 快照。幂等，可以反复跑。
项目里的副本比本技能新时不会被覆盖（会提示先更新技能）。

## 文档随私有仓库提交

`track-docs on` 让文档进主仓库（云端克隆也读得到），`track-docs off` 恢复默认，`track-docs status` 看当前模式。只用于私有仓库；转公开前先 `off`，再把文档从主仓库的全部历史里清掉，并请用户审查确认。

## 关闭或移除 hooks

`python .agents/agentdocs/agentdocs.py uninstall-hooks`：移除全部 hooks，只删 agent-docs 自己写的内容。`--only claude,git` 只移除列出的，`--handoff` 连 handoff 技能一起删。之后 `sync` 不会装回来，要装回用 `install-hooks [--only …]`。命令如果列出"可能还在说已经卸掉的东西"的几行，照着改掉。
没有 hooks 时：开工跑 `context`，收尾跑 `snapshot`。

## 把本技能装到别的 harness

`python "<skill>/scripts/agentdocs.py" install-skill --list` 看可选目标；`--to all` 全装，`--dir <目录>` 装到列表外的技能目录。

## 项目里的日常命令（用副本）

`python .agents/agentdocs/agentdocs.py context | toc [路径] | find 关键词 [路径] | show 路径 [节] | check | snapshot -m 说明 | log [路径] | restore 路径 [版本] | install-hooks [--only claude,antigravity,codex,git] | uninstall-hooks [--only …] [--handoff] | track-docs on|off|status`

`context` 打印 STATE.md + 最近 5 条决策 + 实时 git 信息（分支、最近提交、未提交改动、STATE 是否过时）；Claude Code / Antigravity / Codex 的 SessionStart 会自动注入同样内容，其他工具开工时手动跑。

`toc` / `find` / `show` 让 agent 只读需要的那一节（大项目省 token；Claude Code / Antigravity / Codex 里整份读超过 300 行的受管文档，每个会话第一次会被 PreToolUse 拦下并回给章节目录，坚持再读一次就放行——正确性优先），`show` / `find` 总附带面包屑、导语和同级节，配合常驻的「目标与总体规划」防止只盯局部。

从 0.4 及更早升级的项目：`sync` 不改项目自己的文档。想要新增的 `decisions.md`、STATE 的「目标与总体规划」和新版 AGENTS.md 开工三步（拿全局 → 按需读细节 → 对齐整体），参照 `<skill>/assets/project/` 的模板手动合并（新建 decisions.md 后记得登记到 `docs/state/INDEX.md`）。
