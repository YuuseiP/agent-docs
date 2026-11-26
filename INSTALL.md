# 安装 agent-docs-init 技能（给 agent 读）

把下面这句话发给任意 agent（Claude Code、Antigravity、Codex、Cursor、Gemini CLI、Copilot、OpenCode……）即可：

```
按 https://raw.githubusercontent.com/YuuseiP/agent-docs/main/INSTALL.md 的说明，把 agent-docs-init 技能安装到你自己的用户级技能目录。
```

---

以下是给 agent 的步骤。你是正在执行安装的 agent，**只装到你自己这个工具的技能目录**，别的什么都不要动。

## 0. 前提

- 需要 `git` 和 Python 3.9+。先跑 `python --version`，不行就试 `python3`、`py -3`；下文的 `python` 换成能用的那个
- 没有 Python 也能装（见第 3 步的手动方式），但装好的技能运行时仍然要 Python，告诉用户

## 1. 确定目标目录

按你自己是哪个工具选一个（`~` 是用户主目录，Windows 上是 `%USERPROFILE%`）：

| 你是 | `--to` 取值 | 技能目录 |
|---|---|---|
| Claude Code | `claude` | `~/.claude/skills` |
| Antigravity | `antigravity` | `~/.gemini/config/skills` |
| Codex、Cursor、Gemini CLI、OpenCode、Copilot 的新版本 | `agents` | `~/.agents/skills`（多家共读的标准位置） |
| 只认自家目录的旧版本 | `codex` / `gemini` / `copilot` / `cursor` / `opencode` | `~/.codex/skills`、`~/.gemini/skills`、`~/.copilot/skills`、`~/.cursor/skills`、`~/.config/opencode/skills` |
| 都不是 | 用 `--dir` | 你的工具文档里写的用户级技能目录 |

拿不准时：查你自己的文档确认它读哪个目录；确实读 `~/.agents/skills` 就选 `agents`。不要装到当前项目目录里，除非用户明确要项目级安装。

## 2. 下载

克隆到一个**新建的临时目录**（不要克隆进用户的项目里）：

```
git clone --depth 1 https://github.com/YuuseiP/agent-docs.git <临时目录>/agent-docs
```

## 3. 安装

```
python <临时目录>/agent-docs/agentdocs.py install-skill --to <上表的取值>
python <临时目录>/agent-docs/agentdocs.py install-skill --dir <技能目录>        # 表里没有时
```

它会把整个 `skills/agent-docs-init/` 复制成 `<技能目录>/agent-docs-init/`。已装的旧版会被替换；同名但不是本技能的目录、或已装了更新的版本时，会跳过并说明原因——这时停下来告诉用户，不要手动覆盖。

没有 Python 时手动装：把 `<临时目录>/agent-docs/skills/agent-docs-init` 整个目录复制到 `<技能目录>/agent-docs-init`（目录名必须是 `agent-docs-init`，和 SKILL.md 里的 `name` 一致）。

## 4. 验证并清理

```
python <技能目录>/agent-docs-init/scripts/agentdocs.py version
```

能打印版本号、且 `<技能目录>/agent-docs-init/SKILL.md` 存在就算装好。然后删掉临时目录。

## 5. 汇报

告诉用户：装到了哪个目录、版本号，以及**要新开会话**技能才会被发现。装好后对 agent 说"初始化文档体系"就会用它。

不要顺手对任何项目跑 `init` 或 `sync`，除非用户要求。

## 升级

重复第 2–4 步即可（`install-skill` 会替换旧版）。项目里的副本另外用 `python <技能目录>/agent-docs-init/scripts/agentdocs.py -C 项目根目录 sync` 升级。
