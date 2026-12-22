# agent-docs 参考手册

命令、hooks、设计取舍和扩展方法。先看介绍和安装：[README](../README.md)。

- 整个工具就是一个 [Agent Skills](https://agentskills.io) 技能包 `skills/agent-docs-init/`，任何支持 SKILL.md 的 harness 都能装
- 单文件、只用标准库（Python 3.9+）：`scripts/agentdocs.py` 会被原样复制到每个项目的 `.agents/agentdocs/`
- 文档默认不进项目的主 git 仓库，由项目根目录下的本地仓库 `.agentdocs.git` 做快照，不推送到任何远端；私有仓库可以改成随代码提交（`track-docs on`）

## 目录

```
skills/agent-docs-init/        ← 技能包（自包含，整体复制即可安装）
  SKILL.md                     给 agent 的步骤；用相对路径 <skill>/scripts/agentdocs.py，装到哪都能用
  scripts/agentdocs.py         本体
  assets/project/**.tmpl       init 生成的骨架（占位符 {{name}} {{today}} {{tool}}）
agentdocs.py                   兼容入口，转发到 scripts/agentdocs.py
docs/REFERENCE.md            本文件
tests/
```

## 安装技能

**让 agent 自己装**：把这句话发给任意 harness 里的 agent，它会按 [INSTALL.md](../INSTALL.md) 克隆、安装到它自己的技能目录、验证并清理：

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

按需阅读（只读需要的那一节）：`toc [路径]`（不带路径是文档地图；带路径列章节 + 行号，Markdown 按标题、代码按定义，标出偏长的节）、`find 关键词 [路径]`（命中按所在章节归组）、`show 路径 [节号|标题关键词|L起-止]`（只打印一节，附面包屑、导语、同级节；超过 150 行的文档不带节时只给目录）。

在项目里用副本：`python .agents/agentdocs/agentdocs.py context | check | snapshot -m 说明 | log [路径] | restore 路径 [版本] | install-hooks [--only claude,antigravity,codex,git] | uninstall-hooks [--only …] [--handoff] | track-docs on|off|status | harnesses`。`context` 打印 STATE.md + 实时 git 信息（分支、最近提交、未提交改动、STATE 是否过时），给没有 SessionStart hook 的工具开工时用。`check` 只扫描受管文档（不扫外部抓取/数据目录），并支持在 `INDEX.md` 接近 40 行时通过 `archive*.md` 或子目录 `INDEX.md` 登记下级文档。

**私有仓库让文档随代码提交**：`track-docs on` 写一个标记文件 `.agents/agentdocs/track-docs`（随主仓库提交，云端克隆也认得），从 `.gitignore` 去掉文档路径，把 AGENTS.md §3 那条规则换成「文档随私有仓库提交，转公开前必须先审查」；还被别的忽略规则挡着的文档会列出来。`/.agentdocs.git/`、`/.claude/settings.local.json`、`/.claude/worktrees/` 仍不提交，pre-commit 和 `check` 改为只拦这三样；`/.codex/hooks.json` 也留在 `.gitignore` 里（写的是本机绝对路径）。`sync` 会保持该模式。`track-docs off` 恢复默认并 `git rm --cached` 文档，但历史提交里仍有，公开前要重写历史或另建干净仓库。`track-docs status` 查看当前模式。

克隆下来的那份能直接用，`.agentdocs.git` 会自动新建；git 不带 hooks，要 pre-commit 就在克隆里跑一次 `install-hooks --only git`（用 Codex 的再加 `codex`）。

**关闭 hooks**：`uninstall-hooks` 移除全部 hooks，`--only claude,git` 只移除列出的，`--handoff` 连两份 handoff 技能一起删（先快照，并打印找回命令）。只删 agent-docs 自己写的：配置文件里你的其他内容、你自己的 pre-commit 都不动。关掉了什么记在 `.agents/agentdocs/disabled`，之后 `sync` 不会装回来；直接从配置里手动删掉的，`sync` 也认得、不会装回来。要重新装：`install-hooks [--only …]`。没有 hooks 时文档照常可用：开工跑 `context`，收尾跑 `snapshot`。

要彻底移除：先 `uninstall-hooks --handoff`，再删 `.agents/agentdocs/`、`.agentdocs.git/`（历史快照随之消失）和 `.gitignore` 里 `# agent-docs` 那一块。文档都是普通 Markdown，可以留着，只要删掉 AGENTS.md 里提到 `agentdocs.py` 的几处。

**改了本体之后**：跑测试，`install-skill` 更新各 harness 里的技能包，再对每个用到它的项目 `sync`。改版本号时同步改 `SKILL.md` 的 `metadata.version`（有测试盯着）。

## 谁在守规则

| 层 | 覆盖 | 做什么 |
|---|---|---|
| `AGENTS.md`（`CLAUDE.md` 的 `@AGENTS.md`、`GEMINI.md` 的 `@./AGENTS.md` 转发） | Claude Code、Codex、Cursor、Copilot、Gemini CLI、Antigravity | 规则本身：路由、硬约束（含交付前必测）、收尾协议 |
| `.agents/skills/handoff`（`.claude/skills/handoff` 转发） | 支持 Agent Skills 标准的工具 | 收尾步骤 |
| harness `claude` | Claude Code | SessionStart 注入 STATE.md + 最近决策 + git 实况（STATE 过时会报警）；PreToolUse 对"不带 offset/limit 整份 Read 超过 300 行的受管文档"每个会话每份先拦一次，拦截理由里直接给章节目录、要求把相关节都读到；再 Read 一次整份就放行（正确性优先：拿不准时宁可整份读）。代码文件不管；Stop 校验，不通过就拦下让它修，通过就快照；会话改了代码而 `docs/state/` 没动时提醒一次 |
| harness `antigravity` | Antigravity（含 agy CLI） | 同上（读文件工具是 `read_file` / `view_file`） |
| harness `codex` | Codex CLI / IDE | 同上，写在 `.codex/hooks.json`：SessionStart 注入（不截断）；PreToolUse:Bash 解析 shell 命令，`cat` / `Get-Content` 等整份读大文档时同样先拦一次（带 `-TotalCount` / `head` / `sed -n` / `rg` 之类的放行）；Stop 校验 + 快照 + 提醒。**Codex 只在受信任项目里加载项目 hook，且每个 hook 要在 `/hooks` 里信任一次**，命令变了要重新信任；工具只读 `~/.codex/config.toml` 提醒，不替你写信任 |
| harness `git` | **任何**会 commit 的工具和人 | pre-commit 拒绝文档入主仓库（`track-docs on` 时只拒绝本地私有文件）；校验通过就快照。文档有问题、快照失败都不拦提交；已有你自己的 pre-commit 时不覆盖，只告诉你该加哪一行 |
| `.agentdocs.git` | 全部 | 被谁改坏都能 `restore` |

## 设计取舍（参考了哪些同类项目）

| 借鉴自 | 做法 | 在这里怎么落地 |
|---|---|---|
| [AGENTS.md](https://agents.md) 标准 | 根目录一份短的 agent 说明，命令写清楚 | AGENTS.md 只做路由（≤ 80 行），验证命令写进 §3 |
| Anthropic《Effective harnesses for long-running agents》 | 每个会话开工先看进度文件 + git log | SessionStart / `context` 同时给 STATE.md 和 git 实况，不靠人手写"未提交改动" |
| Cline / Roo Memory Bank | 跨会话的持久化上下文；Roo 有 decisionLog | 只自动注入一份 ≤ 60 行的 STATE，其余按 INDEX 按需读；已定决策进只追加的 `decisions.md` |
| planning-with-files（Manus 式） | 用 hook 在关键点提醒 agent 回到文件 | Stop 时"改了代码却没动 docs/state"提醒一次，不每回合唠叨 |
| superpowers `verification-before-completion` | 先拿证据再宣称完成 | AGENTS.md §3「交付前必测」 |
| 代码 agent 的"先搜索定位再读"（grep → 按行读） | 大文件不整份读 | `toc` / `find` 给章节和行号，`show` 只打印一节；decisions 开工只带最近 5 条 |

**按需读，但不丢整体**：细节文档只读一节会让 agent 只盯局部。对策是两层：全局层（STATE 的「目标与总体规划」+ 最近决策 + git 实况）每次开工自动注入、常驻上下文；细节层按需读，且 `show` / `find` 每次都附上面包屑（文档 > 上级节）、文档导语和同级节目录，让 agent 知道这一节在整体里的位置。AGENTS.md 开工第 3 步要求动手前对照总体规划，改接口 / 跨模块行为前先 `find` 查其他引用和决策。

刻意不做的：Memory Bank 那种每次开工通读 6 个文件（费 token）；spec-kit 那种固定的 spec → plan → tasks 流程（太重，文档分区交给项目自己定）。

## 新增 harness（hooks）

在 `scripts/agentdocs.py` 的「harness 注册表」一节加一个类：

```python
@register
class Foo(Harness):
    name = "foo"
    summary = "Foo：……"
    managed = [".foo/hooks.json"]     # 它在项目里的配置：跟文档一起快照、不进主仓库
    ignore = ["/.foo/hooks.json"]     # 对应 .gitignore 行（sync 会补上）
    reads_stdin = True                # hook 的 stdin 有没有 JSON payload

    def detect(self, root): ...       # 默认安装与否
    def install(self, root): ...      # 写配置；必须幂等，先删掉旧的 agentdocs 条目，别人的 hook 原样保留
    def uninstall(self, root): ...    # 只删自己的条目；没装过也不能报错
    def dropped(self, root): ...      # 配置还在、自己的条目没了 = 用户手动删过，sync 就不装回来
    def handle(self, event, root, payload): ...
```

配置是 `{"hooks": {事件: [{"matcher": …, "hooks": […]}]}}` 这种结构的（Claude Code、Codex），继承 `HookTableHarness` 并写上 `config = "配置的相对路径"`，`uninstall` 和 `dropped` 就不用自己写。读写用户的配置用 `load_config` / `save_config`：保留 BOM 和换行符，读不懂就报 `ConfigError`，不覆盖。

核心动作已经和 harness 无关，适配器只负责接线：

- `state_context(root)`：开工时注入的文本（STATE.md + 最近决策 + `git_facts()`）
- `outline()` / `toc()` / `find()` / `show()`：按需阅读；章节边界 = 到下一个同级或更高级标题为止，代码块里的 `#` 不算标题
- `session_begin(root, 会话 id)` / `session_nudge(root, 会话 id)`：记录会话开始时的代码与 docs/state 指纹；回合结束时"改了代码却没动文档"就返回一次性提醒
- `guard(root, 说明)`：校验，通过就快照；返回问题列表，由适配器决定是拦下还是放行
- `rejected_staged(root)`：主仓库暂存区里不该有的文档

hook 命令统一写成 `python "<项目根>/.agents/agentdocs/agentdocs.py" hook <harness> <事件>`（`hook_command()` 生成；机器上没有能用的 `python` 时写 `python3` 或 `py`）。然后在 `tests/test_agentdocs.py` 加一组场景，至少覆盖：注入、拦截与放行、快照、`sync` 两次不重复、卸载后只剩用户自己的内容。

注意（踩过的坑）：

- 在 git hook 里调用文档仓库的 git，必须去掉 `GIT_INDEX_FILE` 等变量，否则文档会被写进主仓库索引（`dgit()` 已处理）
- 让 git 列路径必须带 `-z`：默认会把中文和带空格的路径加引号、转义，按前缀判断就漏掉它们，文档能混进主仓库（用 `git_paths()` / `git_status()`）
- 文档仓库不能受用户环境影响：没配 git 身份、开了提交签名、全局 hooks、`i18n.logOutputEncoding=gbk`、项目的 `.gitattributes`，都会让快照失败或还原出错；对策在 `dgit()`、`commit()` 和 `DOC_ATTRIBUTES`
- 快照失败抛 `SnapshotError`，说清原因和办法；不能挡住主仓库的提交，也不自动删 `.agentdocs.git`
- git worktree 里没有工具副本，pre-commit 要回主工作区去找；`track-docs on` 的克隆里没有 `.agentdocs.git`，文件 mtime 也都是克隆的时间
- hook 输出 JSON 用 ASCII 转义：Windows 上 hook 管道可能按 GBK 解码
- 带"拦下"语义的事件要有防死循环的出口（Claude 的 `stop_hook_active`）；续跑那一回合仍要校验 + 快照，只是不再拦。Antigravity 实测续跑时 `continuationActive` 仍是 False（文档也没写这个字段），可靠的是 `executionNum`（同一对话每次执行 +1）：记下拦截时的 N，下次是 N+1 就放行
- Antigravity CLI 的读文件工具叫 `read_file`（参数 `Path` / `StartLine` / `EndLine`），和官方文档里的 `view_file`（`AbsolutePath`）不一样，matcher 两个都写；PreToolUse 的 deny 理由会作为工具错误回给模型
- Codex 只有 shell 工具，读文件就是跑 `Get-Content` / `cat`（Windows 上是 `pwsh -Command "Get-Content -Raw -LiteralPath 'docs\x.md'"`），所以 PreToolUse 只能挂 `^Bash$` 再解析命令：只拦"读命令 + 没有行数参数 + 没接过滤/截断管道"的整份读，`| Select-String`、`| Select-Object -First`、`sed -n`、`rg` 都放行。拦截理由要用各 harness 自己的工具说法（`READ_HOW`），否则 agent 照着做不到
- Codex 的项目 hook 要项目受信任且每个 hook 在 `/hooks` 里信任过才执行，信任按命令哈希记，命令一变就要重新信任。所以 hook 命令只含项目路径和子命令，升级版本、`sync` 都不改它；工具只读 `~/.codex/config.toml` 判断要不要提醒，绝不替用户写信任
- 用 `codex exec` 实测：`--dangerously-bypass-hook-trust` 跳过 hook 信任，项目信任用 `-c "projects={'<Windows 路径>'={trust_level=\"trusted\"}}"`（TOML 字面量字符串；点号路径写法和双引号转义都不认），stdin 接 `/dev/null`。别加 `-s workspace-write`：Windows 上会让所有命令 "blocked by policy"
- hook 的 stdin 按字节读再按 UTF-8（replace）解码：Windows 上 Antigravity 传来的 `lastUserInput` 是 GBK，按文本读会整体失败、丢掉 `conversationId`
- Claude Code 的 hook 不要写 `"shell": "bash"`：Windows 上独立 CLI 找不到 Git Bash（如装在非默认路径）时整个 hook 直接失败、注入和校验全部静默失效。改用 `${CLAUDE_PROJECT_DIR}`（Claude Code 自己替换），bash / PowerShell 都能跑

## 测试

```
python -m unittest discover -s tests -v
```

在临时 git 仓库里跑真实的 init、hooks 和 commit，并在临时 HOME 里验证技能包安装。
