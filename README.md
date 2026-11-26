# agent-docs

给 agent 读的分级文档体系（`AGENTS.md` 路由 → 目录 `INDEX.md` → 文档章节）的初始化与守护工具。

- 整个工具就是一个 [Agent Skills](https://agentskills.io) 技能包 `skills/agent-docs-init/`，任何支持 SKILL.md 的 harness 都能装
- 单文件、只用标准库（Python 3.9+）：`scripts/agentdocs.py` 会被原样复制到每个项目的 `.agents/agentdocs/`
- 文档不进项目的主 git 仓库，由项目根目录下的本地仓库 `.agentdocs.git` 做快照，不推送到任何远端

## 目录

```
skills/agent-docs-init/        ← 技能包（自包含，整体复制即可安装）
  SKILL.md                     给 agent 的步骤；用相对路径 <skill>/scripts/agentdocs.py，装到哪都能用
  scripts/agentdocs.py         本体
  assets/project/**.tmpl       init 生成的骨架（占位符 {{name}} {{today}} {{tool}}）
agentdocs.py                   兼容入口，转发到 scripts/agentdocs.py
tests/
```

## 安装技能

**让 agent 自己装**：把这句话发给任意 harness 里的 agent，它会按 [INSTALL.md](INSTALL.md) 克隆、安装到它自己的技能目录、验证并清理：

```
按 https://raw.githubusercontent.com/YuuseiP/agent-docs/main/INSTALL.md 的说明，把 agent-docs-init 技能安装到你自己的用户级技能目录。
```

**手动装**（已克隆本仓库）：

```
python agentdocs.py install-skill                    # 默认装到 ~/.claude/skills 和 ~/.agents/skills
python agentdocs.py install-skill --list             # 看所有目标
python agentdocs.py install-skill --to all           # claude、agents、antigravity、codex、gemini、copilot、cursor、opencode 全装
python agentdocs.py install-skill --dir 某个技能目录   # 列表外的 harness
```

| 目标 | 目录 | 谁读 |
|---|---|---|
| `claude` | `~/.claude/skills` | Claude Code；Cursor、OpenCode、Copilot 也兼容读 |
| `agents` | `~/.agents/skills` | 跨工具标准位置：Codex、Cursor、Gemini CLI、OpenCode、Copilot |
| `antigravity` | `~/.gemini/config/skills` | Antigravity |
| `codex` / `gemini` / `copilot` / `cursor` / `opencode` | 各家自己的目录 | 只认自家目录的旧版本 |

不用这个仓库也能装：把 `skills/agent-docs-init/` 整个目录复制进目标 harness 的技能目录就行；按 `skills/*/SKILL.md` 扫描仓库的通用安装器也能直接识别。
同一个工具同时读两个目录时（比如 Cursor 同时读 `~/.claude/skills` 和 `~/.agents/skills`），可能看到两份同名技能，内容一样，不影响使用。

安装规则：已有的旧版（包括 0.2 只有一个 SKILL.md 的）整体替换；同名但不是本技能的目录不碰；已装的版本更新时不降级。

## 用法

装好技能后，对 agent 说"初始化文档体系"即可。手动跑也行（`<skill>` 是技能目录，也可以直接用本仓库根目录的 `agentdocs.py`）：

```
python <skill>/scripts/agentdocs.py -C 项目根目录 init --name 项目名   # 新项目
python <skill>/scripts/agentdocs.py -C 项目根目录 sync                 # 升级已有项目（幂等；项目副本更新时不降级）
```

在项目里用副本：`python .agents/agentdocs/agentdocs.py check | snapshot -m 说明 | log [路径] | restore 路径 [版本] | install-hooks [--only claude,antigravity,git] | harnesses`。`check` 只扫描受管文档（不扫外部抓取/数据目录），并支持在 `INDEX.md` 接近 40 行时通过 `archive*.md` 或子目录 `INDEX.md` 登记下级文档。

**改了本体之后**：跑测试，`install-skill` 更新各 harness 里的技能包，再对每个用到它的项目 `sync`。改版本号时同步改 `SKILL.md` 的 `metadata.version`（有测试盯着）。

## 谁在守规则

| 层 | 覆盖 | 做什么 |
|---|---|---|
| `AGENTS.md`（`CLAUDE.md` 的 `@AGENTS.md`、`GEMINI.md` 的 `@./AGENTS.md` 转发） | Claude Code、Codex、Cursor、Copilot、Gemini CLI、Antigravity | 规则本身：路由、硬约束（含交付前必测）、收尾协议 |
| `.agents/skills/handoff`（`.claude/skills/handoff` 转发） | 支持 Agent Skills 标准的工具 | 收尾步骤 |
| harness `claude` | Claude Code | SessionStart 注入 STATE.md；Stop 校验，不通过就拦下让它修，通过就快照 |
| harness `antigravity` | Antigravity | SessionStart 注入 STATE.md；Stop 校验，不通过就拦下让它修，通过就快照 |
| harness `git` | **任何**会 commit 的工具和人 | pre-commit 拒绝文档入主仓库；校验通过就快照 |
| `.agentdocs.git` | 全部 | 被谁改坏都能 `restore` |

## 新增 harness（hooks）

在 `scripts/agentdocs.py` 的「harness 注册表」一节加一个类：

```python
@register
class Codex(Harness):
    name = "codex"
    summary = "Codex：……"
    managed = [".codex/hooks.json"]   # 它在项目里的配置：跟文档一起快照、不进主仓库
    ignore = ["/.codex/"]             # 对应 .gitignore 行（sync 会补上）
    reads_stdin = True                # hook 的 stdin 有没有 JSON payload

    def detect(self, root): ...       # 默认安装与否
    def install(self, root): ...      # 写配置；必须幂等，先删掉旧的 agentdocs 条目，别人的 hook 原样保留
    def handle(self, event, root, payload): ...
```

核心动作已经和 harness 无关，适配器只负责接线：

- `state_context(root)`：开工时注入的文本
- `guard(root, 说明)`：校验，通过就快照；返回问题列表，由适配器决定是拦下还是放行
- `rejected_staged(root)`：主仓库暂存区里不该有的文档

hook 命令统一写成 `python "<项目根>/.agents/agentdocs/agentdocs.py" hook <harness> <事件>`（`hook_command()` 生成）。然后在 `tests/test_agentdocs.py` 加一组场景，至少覆盖：注入、拦截与放行、快照、`sync` 两次不重复。

注意（踩过的坑）：

- 在 git hook 里调用文档仓库的 git，必须去掉 `GIT_INDEX_FILE` 等变量，否则文档会被写进主仓库索引（`dgit()` 已处理）
- hook 输出 JSON 用 ASCII 转义：Windows 上 hook 管道可能按 GBK 解码
- 带"拦下"语义的事件要有防死循环的出口（Claude 的 `stop_hook_active`、Antigravity 的 `continuationActive`）

## 测试

```
python -m unittest discover -s tests -v
```

在临时 git 仓库里跑真实的 init、hooks 和 commit，并在临时 HOME 里验证技能包安装，大约 20 秒。
