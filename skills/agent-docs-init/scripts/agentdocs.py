"""agent-docs：给 agent 读的分级文档体系（AGENTS.md 路由 → 目录 INDEX → 文档章节）的工具。

只用标准库，Python 3.9+，单文件：会被原样复制到每个项目的 .agents/agentdocs/agentdocs.py。
本体放在技能包 agent-docs-init/ 里（SKILL.md + scripts/agentdocs.py + assets/project/ 模板），
这个技能包可以整体装进任何支持 Agent Skills（SKILL.md）的 harness。
文档（AGENTS.md / CLAUDE.md / GEMINI.md / docs/ / .agents/ / 各 harness 的配置）默认不进主 git 仓库，
由项目根目录下独立的本地仓库 .agentdocs.git 做版本快照，不推送到任何远端。
私有仓库可以 track-docs on：文档随主仓库一起提交（云端会话也读得到），.agentdocs.git 照常快照；
转公开前先 track-docs off，再把文档从主仓库历史里清掉。

在项目里（用副本）：
  context                    打印开工上下文：STATE.md + 最近决策 + 实时 git 信息（没有 SessionStart hook 的工具开工时跑）
  toc [路径] [--depth N]      不带路径：文档地图；带路径：章节目录 + 行号（Markdown 按标题，代码按定义）
  find 关键词 [路径]           在文档里搜，按所在章节归组，告诉你该读哪一节
  show 路径 [节]              只打印一节（章节号 / 标题关键词 / L起-止），附面包屑、导语和同级节
  check                      校验：死链 / 未登记 / 行数上限 / 主仓库不得跟踪文档（track-docs on 时改为不得跟踪本地私有文件）
  track-docs on|off|status   私有仓库让文档随主仓库提交（on），或恢复默认的不进主仓库（off）
  snapshot [-m 说明]          校验通过后把文档提交到 .agentdocs.git（无变化则跳过）
  log [路径]                  查看快照历史
  restore 路径 [版本]          从快照恢复（默认最近一次正常快照）；恢复前先把当前内容存一版
  install-hooks [--only a,b]  安装各 harness 的 hooks（默认装所有检测到的）
  uninstall-hooks [--only a,b] [--handoff]
                             移除 hooks（默认全部；--handoff 连 handoff 技能一起删），只删 agent-docs 自己的；之后 sync 不会装回来
  harnesses                  列出支持的 harness
  hook <harness> <事件>        供 hooks 调用（stdin 是 harness 传来的 JSON）

只能用本体（技能包里的 scripts/agentdocs.py，旁边要有 assets/project/）：
  init [--name 项目名]        生成骨架 + 本地文档仓库 + hooks；已有文件不覆盖
  sync                       把本体复制到项目、重装 hooks（关掉过的不装）、补 .gitignore（升级用，幂等）
  install-skill [--to a,b|all] [--dir 目录]
                             把整个技能包装到各 harness 的用户级技能目录（默认 claude,agents；--list 看全部）

-C 目录：指定项目根目录（默认：副本所在项目，或当前目录）。

新增 harness：写一个 Harness 子类并加 @register，见 README「新增 harness」。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote

VERSION = "0.6.0"
HERE = Path(__file__).resolve()
TOOL_REL = ".agents/agentdocs/agentdocs.py"
SKILL_NAME = "agent-docs-init"
SKILL_DIR = HERE.parent.parent                      # 技能包根目录（SKILL.md 所在）
TEMPLATES = SKILL_DIR / "assets" / "project"        # 只有技能包里的本体旁边才有

# install-skill 的目标：harness → 用户级技能目录。Agent Skills 是开放标准，同一个技能包到处通用，
# 区别只在各家去哪找；~/.agents/skills 是多家共读的位置。列表外的用 --dir。
SKILL_TARGETS = {
    "claude": ("~/.claude/skills", "Claude Code（Cursor、OpenCode、Copilot 也会读）"),
    "agents": ("~/.agents/skills", "跨工具标准位置：Codex、Cursor、Gemini CLI、OpenCode、Copilot"),
    "antigravity": ("~/.gemini/config/skills", "Antigravity"),
    "codex": ("~/.codex/skills", "旧版 Codex"),
    "gemini": ("~/.gemini/skills", "Gemini CLI"),
    "copilot": ("~/.copilot/skills", "GitHub Copilot"),
    "cursor": ("~/.cursor/skills", "Cursor"),
    "opencode": ("~/.config/opencode/skills", "OpenCode"),
}
DEFAULT_SKILL_TARGETS = ["claude", "agents"]

CORE_MANAGED = ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "docs", ".agents"]
CORE_IGNORE = ["/AGENTS.md", "/CLAUDE.md", "/GEMINI.md", "/docs/", "/.agents/", "/.agentdocs.git/"]
# [文字](路径)、[文字](<带空格的 路径>)、[文字](路径 "标题")；路径里允许成对的括号
LINK_RE = re.compile(r"""\[[^\]]*\]\(\s*(?:<([^<>\n]+)>|((?:[^()<>\s]|\([^()\s]*\))+))(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)""")
SKIP_DIRS = {".git", ".agentdocs.git", "node_modules", ".venv", "venv", "worktrees"}
LIMITS = {"AGENTS.md": 80, "docs/state/STATE.md": 60}

# track-docs on：标记文件随主仓库提交，所以云端克隆下来的副本也知道自己是"文档进主仓库"模式
TRACK_MARK_REL = ".agents/agentdocs/track-docs"
# track-docs on 时仍然绝不能进主仓库的：本地文档仓库、个人权限设置、Claude Code 的 worktree（pre-commit 会拒绝）
LOCAL_ONLY = [".agentdocs.git", ".claude/settings.local.json", ".claude/worktrees"]
# track-docs on 时留在 .gitignore 里的行。.codex/hooks.json 写的是本机绝对路径，换台机器就失效，由各机器自己 install-hooks
TRACKED_IGNORE = ["/.agentdocs.git/", "/.claude/settings.local.json", "/.claude/worktrees/", "/.codex/hooks.json"]
UNTRACKED_IGNORE_HEADER = "# agent-docs：给 agent 读的文档不进主仓库（版本在 .agentdocs.git）"
TRACKED_IGNORE_HEADER = "# agent-docs：track-docs on，文档随私有仓库提交；以下仍不提交"
RULE_UNTRACKED_PREFIX = "- **文档不进主 git 仓库**"
RULE_TRACKED_PREFIX = "- **文档随私有仓库提交**"
RULE_UNTRACKED = (RULE_UNTRACKED_PREFIX + "：AGENTS.md、CLAUDE.md、GEMINI.md、`docs/`、`.agents/`、`.claude/` 已在 .gitignore 中，"
                  "不要 `git add -f`；主仓库 pre-commit 会拒绝。文档的版本由本地仓库 `.agentdocs.git` 管（不推送），"
                  f"误改了用 `python {TOOL_REL} restore 路径`")
RULE_TRACKED = (RULE_TRACKED_PREFIX + "（track-docs on）：本仓库是 GitHub **私有**仓库，AGENTS.md、CLAUDE.md、GEMINI.md、"
                "`docs/`、`.agents/`、`.claude/` 随代码一起提交，`.env`、密钥、`.claude/settings.local.json`、`.agentdocs.git/` 永远不提交；"
                f"本地另有 `.agentdocs.git` 快照，误改了用 `python {TOOL_REL} restore 路径`。**转公开前必须先停下审查**："
                f"`python {TOOL_REL} track-docs off`，把这些文档从主仓库**全部历史**里清掉，再查密钥、个人信息、大文件和第三方内容，"
                "审查结果经用户确认后才能改可见性或推送到公开仓库")
INDEX_LIMIT = 40


def is_project_copy() -> bool:
    return HERE.parent.name == "agentdocs" and HERE.parent.parent.name == ".agents"


def default_root() -> Path:
    return HERE.parent.parent.parent if is_project_copy() else Path.cwd()


def run(args: list[str], cwd: Path, env: dict | None = None, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


# git 执行 hook 时会设置 GIT_INDEX_FILE 等变量；文档仓库若继承它们，会把文档写进主仓库的索引（2026-11-19 的事故）
_HOOK_VARS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY",
              "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR"}


# 解析 git log 的输出时不受用户全局配置影响：一律 UTF-8（设了 GBK 时按说明认快照会认错），不混进签名信息
LOG_CONFIG = ["-c", "i18n.logOutputEncoding=utf-8", "-c", "log.showSignature=false"]
# 文档仓库还不跑全局 hook 目录里的 hook
_DOC_CONFIG = [*LOG_CONFIG, "-c", "i18n.commitEncoding=utf-8", "-c", "core.hooksPath=/dev/null"]


def clean_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _HOOK_VARS}


def dgit(root: Path, *args: str) -> subprocess.CompletedProcess:
    return run(["git", *_DOC_CONFIG, f"--git-dir={root / '.agentdocs.git'}", f"--work-tree={root}", "--literal-pathspecs",
                *args], root, env=clean_env())


def git_paths(root: Path, *args: str) -> list[str]:
    """跑 git 的列路径命令（args 里要带 -z），按 NUL 切开。
    不用 -z 时，中文或带空格的路径会被加引号、转义成 \\346\\226…，按前缀判断就会漏掉它们。"""
    return [s for s in run(["git", *args], root).stdout.split("\0") if s]


def git_status(root: Path) -> list[tuple[str, str]]:
    """主仓库的未提交改动：[(两位状态码, 路径)]；改名只取新路径。"""
    out = []
    parts = iter(run(["git", "status", "--porcelain=v1", "-z", "-uall"], root).stdout.split("\0"))
    for e in parts:
        if not e:
            continue
        out.append((e[:2], e[3:]))
        if "R" in e[:2] or "C" in e[:2]:
            next(parts, None)   # 改名 / 复制后面多跟一段原路径
    return out


def quote_paths(paths: list[str]) -> str:
    """拼进给人复制的命令里：带空格等字符的路径加引号。"""
    return " ".join(p if re.fullmatch(r"[\w./+@%=:,-]+", p) else f'"{p}"' for p in paths)


def managed_roots(paths: list[str]) -> list[str]:
    """这些路径落在哪几个受管入口下（给人复制的 git 命令用：列出没被跟踪的入口，git 会整条报错）。"""
    return [m for m in managed() if any(p == m or p.startswith(m + "/") for p in paths)]


def write_text(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def read_doc(p: Path) -> str:
    """读文档：去掉 BOM，坏字节用替换符代替。编码问题由 check 报，不能让一份坏文件弄垮 hook。"""
    return p.read_text(encoding="utf-8-sig", errors="replace")


def lines_of(text: str) -> list[str]:
    """只按换行分行。str.splitlines 遇到换页符、U+2028 也会断开，行号就和编辑器、sed 对不上。"""
    out = text.split("\n")
    return out[:-1] if out[-1] == "" else out


# 改写用户已有的文件（.gitignore、AGENTS.md、各 harness 的 JSON）时用下面这几个：
# 换行符、BOM、非 UTF-8 的字节都原样保留，只动要改的行
def read_raw(p: Path) -> str:
    return p.read_bytes().decode("utf-8", "surrogateescape") if p.exists() else ""


def write_raw(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8", "surrogateescape"))


def eol_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def raw_lines(text: str) -> list[str]:
    return re.findall(r"[^\n]*\n|[^\n]+", text)   # 每行带着自己的换行符


def bare(line: str) -> str:
    return line.strip("\ufeff \t\r\n")


# ================================================================ harness 注册表

class Harness:
    """一个 agent 工具（或 git）的适配器。核心逻辑只有三件事，各 harness 只负责接线：

    - 开工注入：state_context(root) → 文本
    - 收尾守护：guard(root, 说明) → 校验，通过则快照；返回问题列表
    - 拒绝入库：rejected_staged(root) → 主仓库暂存区里不该有的文档
    """
    name = ""
    summary = ""
    managed: list[str] = []   # 这个 harness 在项目里的配置文件，跟文档一起进 .agentdocs.git、不进主仓库
    ignore: list[str] = []    # 对应的 .gitignore 行
    reads_stdin = True        # hook 的 stdin 是否带 JSON payload；git hook 没有，读了可能卡住

    def detect(self, root: Path) -> bool:
        """install-hooks 不带 --only 时，是否默认安装。"""
        return True

    def install(self, root: Path) -> str:
        raise NotImplementedError

    def uninstall(self, root: Path) -> str:
        """只删 agent-docs 自己的条目；没装过也不能出错。"""
        raise NotImplementedError

    def dropped(self, root: Path) -> bool:
        """配置文件还在、里面却没有我们的条目 = 用户手动删过：sync 不能又装回去。"""
        return False

    def handle(self, event: str, root: Path, payload: dict) -> int:
        raise NotImplementedError


class ConfigError(Exception):
    """用户的配置文件读不懂：说明原因，不改动它。"""


def load_config(p: Path) -> dict:
    raw = read_raw(p).lstrip("\ufeff")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        raise ConfigError(f"{p.parent.name}/{p.name} 不是合法的 JSON（{e}），没有改动它；修好后再跑一次 install-hooks") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{p.parent.name}/{p.name} 的顶层不是对象，没有改动它")
    return data


def save_config(p: Path, data: dict) -> None:
    """内容没变就不写（不折腾用户的排版）；要写就沿用原来的 BOM 和换行符。"""
    raw = read_raw(p)
    if p.exists() and load_config(p) == data:
        return
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    write_raw(p, ("\ufeff" if raw.startswith("\ufeff") else "") + text.replace("\n", eol_of(raw)))


# hook 命令里"这是 agent-docs 自己装的"的特征（含 0.1 版的旧子命令）；用户自己写的 snapshot 之类的调用不算
OUR_HOOK_RE = re.compile(r"agentdocs\.py[\"']?\s+(?:hook\s|hook-session-start\b|hook-stop\b|pre-commit\b)")


def is_our_hook(h: dict) -> bool:
    return bool(OUR_HOOK_RE.search(str(h.get("command") or "")))


def foreign_groups(p: Path, hooks: dict, event: str) -> list[dict]:
    """某个事件下去掉 agent-docs 条目之后的 matcher 组；别人的 hook 原样保留（Claude Code / Codex 共用这种结构）。"""
    groups = hooks.get(event) or []
    out = []
    try:
        for g in groups:
            inner = g.get("hooks") or []
            kept = [h for h in inner if not is_our_hook(h)]
            if kept or not inner:
                out.append(g if len(kept) == len(inner) else {**g, "hooks": kept})
    except (AttributeError, TypeError) as e:
        raise ConfigError(f"{p.parent.name}/{p.name} 里 hooks.{event} 的结构看不懂，没有改动它") from e
    return out


def hooks_table(p: Path, data: dict) -> dict:
    if data.get("hooks") is None:
        data["hooks"] = {}
    if not isinstance(data["hooks"], dict):
        raise ConfigError(f"{p.parent.name}/{p.name} 里 hooks 的结构看不懂，没有改动它")
    return data["hooks"]


def finish_uninstall(root: Path, p: Path, data: dict) -> str:
    """写回去掉我们条目之后的配置；什么都不剩就连文件一起删，不留 {} 空壳。"""
    rel = p.relative_to(root).as_posix()
    if data:
        save_config(p, data)
        return f"已从 {rel} 移除，其余配置没动"
    remove_file(root, p)
    return f"已移除 {rel}（里面只有 agent-docs 的内容）"


def remove_file(root: Path, p: Path) -> None:
    """删文件，连同因此变空的上级目录（到项目根为止）。"""
    p.unlink()
    for d in p.parents:
        if d == root:
            break
        try:
            d.rmdir()   # 非空会报错，正好停下
        except OSError:
            break


class HookTableHarness(Harness):
    """Claude Code / Codex 共用的配置结构：{"hooks": {事件: [{"matcher":…, "hooks": [{"command":…}]}]}}。"""
    config = ""

    def _has_ours(self, root: Path) -> bool:
        p = root / self.config
        hooks = hooks_table(p, load_config(p))
        return any(foreign_groups(p, hooks, e) != (hooks[e] or []) for e in hooks)

    def dropped(self, root: Path) -> bool:
        try:
            return (root / self.config).exists() and not self._has_ours(root)
        except ConfigError:
            return False   # 读不懂的交给 install 去报

    def uninstall(self, root: Path) -> str:
        p = root / self.config
        if not p.exists() or not self._has_ours(root):
            return "没有装，跳过"
        data = load_config(p)
        hooks = hooks_table(p, data)
        for event in list(hooks):
            kept = foreign_groups(p, hooks, event)
            if kept == (hooks[event] or []):
                continue
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not hooks:
            del data["hooks"]
        return finish_uninstall(root, p, data)


HARNESSES: dict[str, Harness] = {}


def register(cls: type[Harness]) -> type[Harness]:
    HARNESSES[cls.name] = cls()
    return cls


def managed() -> list[str]:
    return CORE_MANAGED + [m for h in HARNESSES.values() for m in h.managed]


def ignore_lines() -> list[str]:
    out = list(CORE_IGNORE)
    for h in HARNESSES.values():
        out += [l for l in h.ignore if l not in out]
    return out


def is_managed(rel: str) -> bool:
    return any(rel == p or rel.startswith(p + "/") for p in managed())


def docs_tracked(root: Path) -> bool:
    """track-docs on：文档随主仓库提交（只用于私有仓库）。"""
    return (root / TRACK_MARK_REL).is_file()


def tracked_private(root: Path) -> list[str]:
    """track-docs on 时也绝不能进主仓库的文件，若已被跟踪就列出来。"""
    return git_paths(root, "ls-files", "-z", "--", *LOCAL_ONLY)


MIN_PYTHON = "import sys; sys.exit(sys.version_info < (3, 9))"   # 当 python -c 的参数：版本够就退出 0
_python_name = ""


def python_name() -> str:
    """写进 hook 命令的解释器名。优先 python：各台机器写出来一样（Codex 按命令的哈希记信任）；
    macOS 和不少 Linux 只有 python3，Windows 上的 python3 又常是应用商店的占位程序，所以要真跑一下。"""
    global _python_name
    if not _python_name:
        _python_name = "python"
        for name in ("python", "python3", "py"):
            exe = shutil.which(name)
            try:
                if exe and run([exe, "-c", MIN_PYTHON], Path.cwd()).returncode == 0:
                    _python_name = name
                    break
            except OSError:
                pass
    return _python_name


def hook_command(prefix: str, harness: str, event: str) -> str:
    return f'{python_name()} "{prefix}{TOOL_REL}" hook {harness} {event}'


# ---------------------------------------------------------------- 核心动作（与 harness 无关）

STATE_REL = "docs/state/STATE.md"
MAX_COMMITS, MAX_FILES = 5, 10
STALE_SLACK = 120   # 秒


def git_facts(root: Path) -> str:
    """开工时最该知道、又不该手写进 STATE 的事实：分支、最近提交、未提交改动，以及 STATE 是否已过时。

    STATE 过时的判据：它最后一次修改之后，主仓库又有了提交，或有文件被改。
    写 STATE 的 agent 常忘了更新，人也会在会话外改代码；与其指望文档永远新，不如每次开工把落差摆出来。
    """
    if not (root / ".git").exists() or run(["git", "rev-parse", "HEAD"], root).returncode != 0:
        return ""
    state = root / STATE_REL
    status = git_status(root)
    # 宽限：收尾写完 STATE 紧接着的 commit / 小改动（包括 init 自己改的 .gitignore），本来就是 STATE 已记录的工作
    since = state.stat().st_mtime + STALE_SLACK if state.exists() else None
    if since is not None and docs_tracked(root) and STATE_REL not in [p for _, p in status]:
        # 文档随主仓库提交时看它最后一次提交的时间：刚克隆下来的文件 mtime 都是现在，看不出过时
        ct = run(["git", "log", "-1", "--format=%ct", "--", STATE_REL], root).stdout.strip()
        since = int(ct) + STALE_SLACK if ct.isdigit() else since
    branch = run(["git", "branch", "--show-current"], root).stdout.strip() or "（detached HEAD）"
    out = [f"- 分支 `{branch}`，最近提交（* = STATE.md 更新之后的）："]
    newer = 0
    log = run(["git", *LOG_CONFIG, "log", "-200", "--format=%ct\t%h %ad %s", "--date=format:%Y-%m-%d %H:%M"], root)
    for i, line in enumerate(log.stdout.splitlines()):
        ts, _, text = line.partition("\t")
        star = since is not None and ts.isdigit() and int(ts) > since
        newer += star
        if i < MAX_COMMITS:
            out.append(f"  - {'* ' if star else ''}{text}")
        elif not star:
            break
    changed = [(code.strip(), path) for code, path in status if not is_managed(path)]
    stale_files = [p for _, p in changed if since is not None and (root / p).exists()
                   and (root / p).stat().st_mtime > since]
    if changed:
        shown = ", ".join(f"{s} {p}" for s, p in changed[:MAX_FILES]) + (" …" if len(changed) > MAX_FILES else "")
        out.append(f"- 未提交改动 {len(changed)} 个文件：{shown}")
    else:
        out.append("- 工作区干净")
    if since is not None and (newer or stale_files):
        when = datetime.fromtimestamp(since - STALE_SLACK).strftime("%Y-%m-%d %H:%M")
        parts = ([f"{newer} 个新提交"] if newer else []) + ([f"{len(stale_files)} 个文件被改"] if stale_files else [])
        out.append(f"- **STATE.md 可能过时**：它最后修改于 {when}，之后主仓库有 {'、'.join(parts)}。"
                   "先用上面的提交 / 改动核对它的「阶段」和「下一步」，再动手；收尾时把它更新到真实状态")
    return "## 实时 git 信息（自动生成，以此为准；STATE.md 里不用再手写这些）\n\n" + "\n".join(out)


DECISIONS_REL = "docs/state/decisions.md"
RECENT_DECISIONS = 5


def recent_decisions(root: Path) -> list[str]:
    """decisions.md 只追加、会越来越长：开工只带最近几条，其余用 find 按需查。"""
    p = root / DECISIONS_REL
    if not p.exists():
        return []
    rows = [l for l in lines_of(read_doc(p))
            if l.startswith("|") and not re.match(r"^\|[\s|:-]*$", l)]
    return rows[1:][-RECENT_DECISIONS:]   # 去掉表头


def state_context(root: Path, injected: bool = True) -> str | None:
    """开工上下文 = 全局视图（STATE 全文 + 最近决策 + git 实况）。细节文档不进来，按需 toc / find / show。"""
    state = root / STATE_REL
    if not state.exists():
        return None
    head = ("（agent-docs 自动注入，无需再读这个文件）" if injected else "") + "docs/state/STATE.md 当前内容：\n\n"
    facts = git_facts(root)
    dec = recent_decisions(root)
    dec_block = (f"## 最近 {len(dec)} 条已定决策（全部见 {DECISIONS_REL}，按关键词查：`python {TOOL_REL} find 关键词`）\n\n"
                 + "\n".join(dec) + "\n\n") if dec else ""
    return (head + read_doc(state).rstrip() + "\n\n" + dec_block
            + (facts + "\n\n" if facts else "")
            + "细节文档按需读（`toc` / `find` 定位，`show` 只读那一节），但动手前和收尾时都要对照上面的「目标与总体规划」；"
              "规则入口在 AGENTS.md，收尾按 AGENTS.md 的收尾协议执行。")


# ---------------------------------------------------------------- 按需阅读：只读需要的那一节，但不丢整体
# 大项目里整份读文档最费 token。toc 给出章节和行号，find 把命中归到所在章节，show 只打印一节。
# 防"只见局部"：show / find 总带上面包屑（文档标题 > 上级节）、文档导语和同级节目录，
# 让 agent 知道这一节在整体里的位置、旁边还有什么；全局规划则由开工注入的 STATE 常驻。

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
CODE_SYM_RE = re.compile(r"^(\s*)(?:export\s+)?(?:default\s+)?(?:pub(?:\(\w+\))?\s+)?(?:async\s+)?"
                         r"(?:def|class|function|func|fn|interface|struct|enum|trait|impl|type|module)\s+[\w$.<>]+")
LONG_SECTION = 150   # 行；超过的节在 toc 里标出来，建议再拆小节
READ_GUARD_LINES = 300   # 行；Claude Code 整份 Read 超过这么长的受管文档时，每个会话每份只先拦一次（回给目录）
SHOW_MAX = 400


def fenced(lines: list[str]) -> list[bool]:
    """每一行是不是代码块（含围栏行）。按 CommonMark：闭合围栏要用同一种字符、不短于开头、后面没有别的字；
    ```x``` 这种写在一行里的是行内代码，不开代码块。"""
    out, fence = [], ""
    for line in lines:
        m = FENCE_RE.match(line)
        if not fence:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = m.group(1)
            out.append(bool(fence))
        else:
            out.append(True)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = ""
    return out


def outline(text: str, markdown: bool) -> list[tuple[int, int, int, str]]:
    """返回 [(层级, 起始行, 结束行, 标题)]，行号从 1 开始、含首尾。代码文件按顶层 / 缩进的定义近似分节。"""
    lines = lines_of(text)
    items: list[tuple[int, int, str]] = []
    code = fenced(lines) if markdown else []
    for i, line in enumerate(lines, 1):
        if markdown:
            m = None if code[i - 1] else HEADING_RE.match(line)
            if m:
                items.append((len(m.group(1)), i, m.group(2).strip()))
        else:
            m = CODE_SYM_RE.match(line)
            if m:
                items.append((1 if not m.group(1) else 2, i, line.strip()[:100]))
    out = []
    for k, (lvl, start, title) in enumerate(items):
        end = len(lines)
        for lvl2, start2, _ in items[k + 1:]:
            if lvl2 <= lvl:
                end = start2 - 1
                break
        out.append((lvl, start, end, title))
    return out


def _doc_text(root: Path, rel: str) -> tuple[Path, str] | None:
    p = Path(rel)
    p = p if p.is_absolute() else root / p
    if not p.is_file():
        return None
    return p, read_doc(p)


def _rel(root: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def doc_intro(text: str, secs: list[tuple[int, int, int, str]], limit: int = 3) -> list[str]:
    """文档导语：第一个二级（或更深）标题之前的非空行，去掉一级标题本身。"""
    lines = lines_of(text)
    stop = next((s for lvl, s, _, _ in secs if lvl >= 2), len(lines) + 1)
    head = lines[:stop - 1]
    if head and head[0].strip() == "---":   # YAML frontmatter：取 description，其余跳过
        end = next((i for i in range(1, len(head)) if head[i].strip() == "---"), 0)
        desc = [l.split(":", 1)[1].strip() for l in head[1:end] if l.startswith("description:")]
        head = desc + head[end + 1:]
    intro = [l.strip() for l in head if l.strip() and not HEADING_RE.match(l) and not l.lstrip().startswith("|")]
    return [l[:200] for l in intro[:limit]]


def breadcrumb(secs: list[tuple[int, int, int, str]], idx: int) -> list[str]:
    chain, lvl = [], secs[idx][0]
    for j in range(idx - 1, -1, -1):
        if secs[j][0] < lvl:
            chain.append(secs[j][3])
            lvl = secs[j][0]
    return chain[::-1] + [secs[idx][3]]


def toc_text(root: Path, rel: str, depth: int = 3) -> str | None:
    got = _doc_text(root, rel)
    if not got:
        return None
    p, text = got
    md = p.suffix.lower() in (".md", ".markdown")
    secs = outline(text, md)
    out = [f"{_rel(root, p)}（{len(lines_of(text))} 行）"]
    out += [f"  {l}" for l in doc_intro(text, secs)]
    for k, (lvl, s, e, title) in enumerate(secs):
        if lvl <= depth:
            # 只看本节自己的正文（到第一个子节为止）：有子节的父节不算长
            own_end = secs[k + 1][1] - 1 if k + 1 < len(secs) and secs[k + 1][1] <= e else e
            mark = f"  ← 本节 {own_end - s + 1} 行，偏长" if md and lvl >= 2 and own_end - s + 1 > LONG_SECTION else ""
            out.append(f"{'  ' * (lvl - 1)}L{s}-{e}  {('#' * lvl + ' ') if md else ''}{title}{mark}")
    if not secs:
        out.append("  （没有可识别的章节；按关键词查：find 关键词 路径，或按行号读：show 路径 L起-止）")
    return "\n".join(out)


def toc(root: Path, rel: str | None, depth: int) -> int:
    if not rel:
        # 不带路径：只列文档地图（路径、行数、导语第一句），不展开章节，大项目里也很短
        for f in iter_md(root):
            text = read_doc(f)
            intro = doc_intro(text, outline(text, True), 1)
            print(f"{_rel(root, f)}（{len(lines_of(text))} 行）" + (f"  {intro[0][:80]}" if intro else ""))
        print(f"\n看某份的章节和行号：python {TOOL_REL} toc 路径")
        return 0
    t = toc_text(root, rel, depth)
    print(t if t is not None else f"找不到文件：{rel}")
    return 0 if t is not None else 1


# 拦截理由里"怎么读一部分 / 怎么坚持整份读"，按 harness 的工具说法写，agent 才照着做得到
READ_HOW = {
    "claude": ("Read 的 offset/limit", "直接再 Read 一次整份"),
    "antigravity": ("read_file 的 StartLine/EndLine", "直接再整份 read_file 一次"),
    "codex": ("`Get-Content 路径 | Select-Object -Skip N -First M` 或 `sed -n 'a,bp' 路径`",
              "直接把同一条整份读的命令再跑一次"),
}


def big_doc_read_hint(root: Path, file_path: str, who: str = "claude") -> tuple[str, str] | None:
    """整份读一份超过 READ_GUARD_LINES 行的受管文档时，返回 (相对路径, 拦截理由，附章节目录)；其他情况返回 None。"""
    part, whole = READ_HOW.get(who, READ_HOW["claude"])
    if not file_path:
        return None
    p = Path(file_path)
    p = p if p.is_absolute() else root / p
    try:
        rel = p.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None
    if not is_managed(rel) or p.suffix.lower() != ".md" or not p.is_file():
        return None
    n = len(lines_of(read_doc(p)))
    if n <= READ_GUARD_LINES:
        return None
    return rel, (f"agent-docs：{rel} 有 {n} 行，这次先不整份读，下面是章节目录。正确性优先于省 token：\n"
                 f"- 把和任务相关的节都读到：用 `python {TOOL_REL} find 关键词 {rel}` 按任务的几个关键词（含同义词）定位，"
                 f"再用 {part} 或 `python {TOOL_REL} show {rel} 节号|关键词` 读；"
                 "另外用 find 查 docs/state/decisions.md 里的相关决策\n"
                 f"- 拿不准哪些节相关、或要改的东西牵涉全文时：{whole}，第二次会放行，宁可多读也别漏规则\n"
                 "- 读完局部，动手前对照开工时注入的「目标与总体规划」\n\n"
                 + (toc_text(root, rel, 3) or ""))


def _numbered_sections(secs, num: str) -> list[int]:
    pat = re.compile(rf"^(?:§\s*)?{re.escape(num)}(?:\.|\s|、|$)(?!\d)")
    return [i for i, x in enumerate(secs) if pat.match(x[3])]


def _match_sections(secs, sel: str) -> list[int]:
    s = sel.strip().lstrip("§").strip()
    if re.fullmatch(r"\d+(\.\d+)*\.?", s):
        hits = _numbered_sections(secs, s.rstrip("."))
        if hits:
            return hits
    low = s.lower()
    return [i for i, x in enumerate(secs) if low in x[3].lower()]


def show(root: Path, rel: str, sel: str | None) -> int:
    got = _doc_text(root, rel)
    if not got:
        print(f"找不到文件：{rel}")
        return 1
    p, text = got
    lines = lines_of(text)
    secs = outline(text, p.suffix.lower() in (".md", ".markdown"))
    name = _rel(root, p)
    if not sel:
        if len(lines) <= LONG_SECTION:
            start, end, crumb, idx = 1, len(lines), [], None
        else:
            print(f"{name} 有 {len(lines)} 行，不整份打印；先选一节：")
            return toc(root, rel, 3)
    elif (m := re.fullmatch(r"(L?)(\d+)(?:-(\d+))?", sel.strip())) and (
            m.group(1) or m.group(3) or not _numbered_sections(secs, m.group(2))):   # 光一个数字先当节号，没这一节才当行号
        start = max(1, int(m.group(2)))
        end = min(len(lines), int(m.group(3) or start + 80))
        if start > end:
            print(f"{name} 只有 {len(lines)} 行，没有 {sel.strip()}")
            return 1
        idx = max((i for i, x in enumerate(secs) if x[1] <= start), default=None, key=lambda i: secs[i][1])
        crumb = breadcrumb(secs, idx) if idx is not None else []
    else:
        hits = _match_sections(secs, sel)
        if not hits:
            print(f"{name} 里没有匹配「{sel}」的章节；章节如下：")
            return toc(root, rel, 3)
        idx = hits[0]
        _, start, end, _ = secs[idx]
        crumb = breadcrumb(secs, idx)
        if len(hits) > 1:
            print("另有匹配：" + "；".join(f"L{secs[i][1]} {secs[i][3]}" for i in hits[1:6]))
    # 先给位置感：面包屑 + 导语 + 同级节，再给正文
    print(f"== {name} · " + (" > ".join(crumb) if crumb else f"L{start}-{end}"))
    for l in doc_intro(text, secs):
        print(f"   {l}")
    if idx is not None:
        lvl = secs[idx][0]
        parent_end = next((secs[j][2] for j in range(idx - 1, -1, -1) if secs[j][0] < lvl), len(lines))
        parent_start = next((secs[j][1] for j in range(idx - 1, -1, -1) if secs[j][0] < lvl), 0)
        sib = [x for x in secs if x[0] == lvl and parent_start < x[1] <= parent_end]
        if len(sib) > 1:
            print("   同级：" + " | ".join(("▶" if x[1] == secs[idx][1] else "") + f"{x[3][:30]} L{x[1]}" for x in sib[:12])
                  + (" …" if len(sib) > 12 else ""))
    shown_end = min(end, start + SHOW_MAX - 1)
    print()
    for n in range(start, shown_end + 1):
        print(f"{n:>5}  {lines[n - 1]}")
    if shown_end < end:
        print(f"…（本节共 {end - start + 1} 行，只打印了前 {SHOW_MAX} 行；继续：show {rel} L{shown_end + 1}-{end}）")
    return 0


def find(root: Path, query: str, rel: str | None) -> int:
    """在文档里搜关键词（不分大小写），按所在章节归组：告诉你去读哪一节，而不是整份读。"""
    if rel:
        base = Path(rel) if Path(rel).is_absolute() else root / rel
        if not base.exists():
            print(f"找不到路径：{rel}")
            return 1
        files = sorted(base.rglob("*.md")) if base.is_dir() else [base]
    else:
        files = iter_md(root)
    q, shown, total = query.lower(), 0, 0
    for f in files:
        if not f.is_file():
            continue
        text = read_doc(f)
        lines = lines_of(text)
        hits = [i for i, l in enumerate(lines, 1) if q in l.lower()]
        if not hits:
            continue
        secs = outline(text, f.suffix.lower() in (".md", ".markdown"))
        groups: dict[int | None, list[int]] = {}
        for n in hits:
            idx = max((i for i, x in enumerate(secs) if x[1] <= n), default=None, key=lambda i: secs[i][1])
            groups.setdefault(idx, []).append(n)
        print(_rel(root, f))
        for idx, ns in groups.items():
            total += 1
            if shown >= 30:
                continue
            shown += 1
            where = (f"L{secs[idx][1]}-{secs[idx][2]}  " + " > ".join(breadcrumb(secs, idx))) if idx is not None else "（标题之前）"
            print(f"  {where}  · {len(ns)} 处：" + " ".join(f"L{n}" for n in ns[:8]) + (" …" if len(ns) > 8 else ""))
            # 片段：标题行不算（面包屑里已有）；命中少就全列（如 decisions 表里的几行），多就列前 3 处
            body = [n for n in ns if not HEADING_RE.match(lines[n - 1])] or ns
            for n in body if len(body) <= 6 else body[:3]:
                print(f"      L{n}: {lines[n - 1].strip()[:120]}")
    if total == 0:
        print(f"没找到「{query}」")
        return 1
    if total > shown:
        print(f"…共 {total} 个章节命中，只列了前 {shown} 个；换个更具体的词")
    print(f"\n读某一节：python {TOOL_REL} show 路径 L起-止（或章节号 / 标题关键词）")
    return 0


def guard(root: Path, msg: str) -> list[str]:
    errors = check(root)
    if not errors:
        try:
            commit(root, msg)
        except SnapshotError as e:
            errors = [str(e)]
    return errors


# ---------------------------------------------------------------- 收尾提醒（每个会话最多一次）
# 结构校验只能保证文档"没坏"，管不了"忘了写"。会话里改了代码、docs/state 却一字未动时，
# 在回合结束拦一次，让 agent 自己判断：是收尾就更新，不是就一句话放行。只拦一次，避免每回合唠叨。

SESSIONS_FILE = "agentdocs-sessions.json"   # 放在 .agentdocs.git/ 里：不进任何仓库
MAX_SESSIONS = 50


def _digest(*chunks: str | bytes) -> str:
    h = hashlib.sha1()
    for c in chunks:
        h.update(c.encode("utf-8", "replace") if isinstance(c, str) else c)
        h.update(b"\0")
    return h.hexdigest()


def code_fingerprint(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    # 不跑 git diff（大仓库慢）：HEAD 的顶层树 + 状态列表 + 每个脏文件的 mtime，足以发现"本会话动过代码"。
    # 文档不算代码：track-docs on 时只改、只提交文档，不该提醒"改了代码"
    tops = {m.split("/")[0] for m in managed()}
    tree = [e for e in git_paths(root, "ls-tree", "-z", "HEAD") if e.partition("\t")[2] not in tops]
    status = [(code, p) for code, p in git_status(root) if not is_managed(p)]
    mtimes = [f"{p}:{(root / p).stat().st_mtime_ns}" for _, p in status if (root / p).is_file()]
    return _digest(*tree, repr(status), *mtimes)


def docs_fingerprint(root: Path) -> str:
    state_dir = root / "docs" / "state"
    files = sorted(p for p in state_dir.rglob("*") if p.is_file()) if state_dir.exists() else []
    return _digest(*[p.relative_to(root).as_posix() for p in files], *[p.read_bytes() for p in files])


def _sessions(root: Path) -> tuple[Path, dict]:
    sf = root / ".agentdocs.git" / SESSIONS_FILE
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return sf, data if isinstance(data, dict) else {}


def _save_sessions(sf: Path, data: dict) -> bool:
    """先写临时文件再替换：几个会话同时写时，别的会话不会读到半截 JSON。存不下返回 False，由调用方放行。"""
    tmp = sf.with_name(f"{sf.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(dict(list(data.items())[-MAX_SESSIONS:])), encoding="utf-8")
        os.replace(tmp, sf)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def session_begin(root: Path, sid: str) -> None:
    if not sid:
        return
    if docs_tracked(root):   # 云端刚克隆下来的项目还没有文档仓库
        try:
            ensure_docrepo(root)
        except SnapshotError:
            return
    if not (root / ".agentdocs.git").is_dir():
        return
    sf, data = _sessions(root)
    if "code" in data.get(sid, {}):
        return  # resume / compact 时 session_id 不变：保留最初的基线
    data.setdefault(sid, {}).update(code=code_fingerprint(root), docs=docs_fingerprint(root), nudged=False)
    _save_sessions(sf, data)


def session_nudge(root: Path, sid: str) -> str | None:
    """本会话改了代码但 docs/state 没动、且还没提醒过 → 返回提醒文本（并记下已提醒）。"""
    sf, data = _sessions(root)
    base = data.get(sid)
    if not sid or not base or base.get("nudged") or base.get("code") is None:
        return None
    if code_fingerprint(root) == base["code"] or docs_fingerprint(root) != base["docs"]:
        return None
    base["nudged"] = True
    if not _save_sessions(sf, data):
        return None   # 记不住"提醒过了"就不提醒，免得每回合都拦
    return ("agent-docs 提醒（每个会话只提醒一次）：本会话改了代码，但 docs/state/ 还没动。\n"
            "- 如果这是阶段收尾、用户要暂停，或你做出了下次需要知道的决定：按 AGENTS.md 的收尾协议更新 STATE.md"
            "（必要时写 journal），再结束\n"
            "- 如果任务还在进行中，或确实没有值得记录的变化：不用改文档，直接结束本回合即可")


def session_first_deny(root: Path, sid: str, rel: str) -> bool:
    """本会话第一次整份读 rel → 记下并返回 True（拦）；之后返回 False（放行）。记不了会话时一律放行。"""
    if not sid or not (root / ".agentdocs.git").is_dir():
        return False
    sf, data = _sessions(root)
    denied = data.setdefault(sid, {}).setdefault("denied", [])
    if rel in denied:
        return False
    denied.append(rel)
    return _save_sessions(sf, data)


def pre_read_reason(root: Path, sid: str, file_path: str, who: str = "claude") -> str | None:
    """整份读大文档时返回拦截理由，否则 None。正确性优先：同一会话同一份文档只拦第一次（给目录、引导按节读），
    agent 坚持要整份时第二次放行。这个检查只为省 token，出任何问题都放行，不能挡住正常工作。"""
    try:
        hint = big_doc_read_hint(root, file_path, who)
        return hint[1] if hint and session_first_deny(root, sid, hint[0]) else None
    except Exception:
        return None


def rejected_staged(root: Path) -> list[str]:
    staged = git_paths(root, "diff", "--cached", "--name-only", "--diff-filter=d", "-z")
    if docs_tracked(root):
        return [s for s in staged if any(s == p or s.startswith(p + "/") for p in LOCAL_ONLY)]
    return [s for s in staged if is_managed(s)]


# ---------------------------------------------------------------- Claude Code

@register
class ClaudeCode(HookTableHarness):
    name = "claude"
    config = ".claude/settings.json"
    summary = ("Claude Code：SessionStart 注入 STATE.md + 最近决策 + git 实况；PreToolUse 拦整份读大文档（回给章节目录）；"
               "Stop 校验（不通过就拦下）、快照、每会话一次收尾提醒")
    managed = [".claude/skills", ".claude/settings.json"]
    ignore = ["/.claude/"]
    # 事件 → (子命令, 状态提示, matcher)
    EVENTS = {"SessionStart": ("session-start", None, None),
              "PreToolUse": ("pre-read", None, "Read"),
              "Stop": ("stop", "agent-docs 检查文档", None)}

    def install(self, root: Path) -> str:
        sp = root / self.config
        settings = load_config(sp)
        hooks = hooks_table(sp, settings)
        for event, (sub, msg, matcher) in self.EVENTS.items():
            groups = foreign_groups(sp, hooks, event)   # 先去掉旧的 agent-docs 条目（升级时命令可能变了）
            # 不指定 shell：Windows 上 Claude Code 找不到 Git Bash 时，"shell": "bash" 的 hook 会直接失败
            # （独立 CLI 常见）。${CLAUDE_PROJECT_DIR} 由 Claude Code 自己替换，bash / PowerShell 下都能用。
            h = {"type": "command",
                 "command": hook_command("${CLAUDE_PROJECT_DIR}/", self.name, sub), "timeout": 60}
            if msg:
                h["statusMessage"] = msg
            groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [h]})
            hooks[event] = groups
        save_config(sp, settings)
        return ".claude/settings.json（SessionStart、PreToolUse:Read、Stop）"

    def handle(self, event: str, root: Path, payload: dict) -> int:
        # 输出一律 ASCII 转义：Windows 上 hook 的管道可能按 GBK 解码
        sid = str(payload.get("session_id") or "")
        if event == "session-start":
            session_begin(root, sid)
            ctx = state_context(root)
            if ctx:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))
            return 0
        if event == "pre-read":
            inp = payload.get("tool_input") or {}
            if inp.get("offset") is not None or inp.get("limit") is not None:
                return 0   # 已经在按需读
            reason = pre_read_reason(root, sid, str(inp.get("file_path") or ""))
            if reason:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                         "permissionDecisionReason": reason}}))
            return 0
        if event == "stop":
            reason = stop_block_reason(root, sid, payload, "Claude Code")
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}))
            return 0
        print(f"claude：未知事件 {event}", file=sys.stderr)
        return 2


def stop_block_reason(root: Path, sid: str, payload: dict, who: str) -> str | None:
    """Claude Code / Codex 共用的 Stop：校验（通过就快照）；要拦下时返回理由（文档坏了，或每会话一次的收尾提醒）。"""
    errors = guard(root, f"auto: {who} 回合结束 {date.today().isoformat()}")
    if payload.get("stop_hook_active"):
        return None  # 已经因本 hook 续跑过一次：照常校验 + 快照，但不再拦，避免死循环
    if errors:
        return "agent-docs 文档检查未通过，按 AGENTS.md 的收尾协议修好再结束：\n" + "\n".join("- " + e for e in errors)
    return session_nudge(root, sid)


# ---------------------------------------------------------------- Codex

# shell 里"整份读文件"的命令；管道后面接了截取 / 搜索，或带了行数参数，就算按需读
_SHELL_READERS = {"cat", "type", "get-content", "gc", "more", "bat"}
_SHELL_LIMITERS = re.compile(r"^(select-object|select|head|tail|select-string|sls|grep|rg|findstr|sed|awk|"
                             r"where-object|measure-object|wc|less)$", re.I)
_SHELL_RANGE_FLAGS = re.compile(r"^-(totalcount|head|tail|first|last|skip)$", re.I)


def shell_whole_reads(command: str) -> list[str]:
    """从一条 shell 命令里找出"不带范围整份读"的 .md 路径（Codex 没有读文件工具，都走 shell）。"""
    out = []
    for pipeline in re.split(r"\s*(?:;|&&|\|\||\r?\n)\s*", command or ""):
        stages = [s.strip() for s in re.split(r"(?<!\|)\|(?!\|)", pipeline) if s.strip()]
        if not stages:
            continue
        try:
            first = shlex.split(stages[0], posix=False)
        except ValueError:
            first = stages[0].split()
        if not first or first[0].lower().lstrip("&").strip() not in _SHELL_READERS:
            continue
        if any(_SHELL_LIMITERS.match((s.split() or [""])[0]) for s in stages[1:]):
            continue
        args = [a.strip("'\"") for a in first[1:]]
        if any(_SHELL_RANGE_FLAGS.match(a) for a in args):
            continue
        out += [a for a in args if a.lower().endswith(".md") and not a.startswith("-")]
    return out


@register
class Codex(HookTableHarness):
    name = "codex"
    config = ".codex/hooks.json"
    summary = ("Codex：SessionStart 注入 STATE.md + 最近决策 + git 实况；PreToolUse:Bash 拦 shell 整份读大文档（回给章节目录）；"
               "Stop 校验（不通过就拦下）、快照、每会话一次收尾提醒。首次需在 Codex 里用 /hooks 信任")
    managed = [".codex/hooks.json"]
    ignore = ["/.codex/hooks.json"]   # 只忽略这一份：.codex/config.toml 项目可能想进主仓库
    # 事件 → (子命令, matcher, 额外字段)。Codex 默认只收 2500 token 的注入，正确性优先：传全文
    EVENTS = {"SessionStart": ("session-start", "startup|resume|clear|compact", {"additionalContextLimit": 0}),
              "PreToolUse": ("pre-read", "^Bash$", {}),
              "Stop": ("stop", None, {"statusMessage": "agent-docs 检查文档"})}
    STATE_KEYS = {"SessionStart": "session_start", "PreToolUse": "pre_tool_use", "Stop": "stop"}

    def detect(self, root: Path) -> bool:
        return (root / ".codex").exists() or shutil.which("codex") is not None or (Path.home() / ".codex").exists()

    def install(self, root: Path) -> str:
        hp = root / self.config
        data = load_config(hp)
        hooks = hooks_table(hp, data)
        # 命令写项目根的绝对路径：hook 的工作目录是会话 cwd（可能是子目录），且各家 shell 都认带引号的绝对路径。
        # Codex 按命令的哈希记"已信任"，所以命令要稳定；我们的条目追加在最后，不挪动用户已信任的条目的位置。
        prefix = root.resolve().as_posix() + "/"
        positions = {}
        for event, (sub, matcher, extra) in self.EVENTS.items():
            groups = foreign_groups(hp, hooks, event)
            h = {"type": "command", "command": hook_command(prefix, self.name, sub), "timeout": 60, **extra}
            groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [h]})
            positions[event] = len(groups) - 1
            hooks[event] = groups
        save_config(hp, data)
        return ".codex/hooks.json（SessionStart、PreToolUse:Bash、Stop）" + self._trust_note(root, hp, positions)

    def _trust_note(self, root: Path, hp: Path, positions: dict) -> str:
        """只读检查 Codex 的信任记录（不替用户写：那等于绕过它的安全审查）。"""
        cfg = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
        try:
            text = read_doc(cfg)
        except OSError:
            text = ""
        keys = [f"{hp.resolve()}:{self.STATE_KEYS[e]}:{i}:0" for e, i in positions.items()]
        if all(k in text for k in keys):
            return "；Codex 里已有信任记录（命令变了时 Codex 会提示重新信任）"
        proj = "" if str(root.resolve()) in text else "先把本项目设为受信任，"
        return f"；注意：需要在 Codex 里{proj}运行 /hooks 信任这 3 个 agent-docs hook，否则不会执行"

    def handle(self, event: str, root: Path, payload: dict) -> int:
        # 输出一律 ASCII 转义：Windows 上 hook 的管道可能按 GBK 解码
        sid = str(payload.get("session_id") or "")
        if event == "session-start":
            session_begin(root, sid)
            ctx = state_context(root)
            if ctx:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))
            return 0
        if event == "pre-read":
            inp = payload.get("tool_input") or {}
            cwd = Path(str(payload.get("cwd") or root))
            reasons = []
            try:
                for f in shell_whole_reads(str(inp.get("command") or "")):
                    p = Path(f)
                    r = pre_read_reason(root, sid, str(p if p.is_absolute() else cwd / p), "codex")
                    if r:
                        reasons.append(r)
            except Exception:   # 只为省 token：出任何问题都放行
                reasons = []
            if reasons:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                         "permissionDecisionReason": "\n\n".join(reasons)}}))
            return 0
        if event == "stop":
            reason = stop_block_reason(root, sid, payload, "Codex")
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}))
            return 0
        print(f"codex：未知事件 {event}", file=sys.stderr)
        return 2


# ---------------------------------------------------------------- Antigravity

@register
class Antigravity(Harness):
    name = "antigravity"
    summary = ("Antigravity：SessionStart 注入 STATE.md + 最近决策 + git 实况；PreToolUse 拦整份读大文档（回给章节目录）；"
               "Stop 校验（不通过就拦下）、快照、每会话一次收尾提醒")
    # .agents/hooks.json 已在 CORE_MANAGED 的 .agents 与 CORE_IGNORE 的 /.agents/ 下
    # 事件 → (子命令, matcher)；读文件工具 CLI 里叫 read_file（Path/StartLine/EndLine），文档里叫 view_file（AbsolutePath）
    EVENTS = {"SessionStart": ("session-start", None), "PreToolUse": ("pre-read", "read_file|view_file"),
              "Stop": ("stop", None)}
    HOOK_NAME = "agent-docs"

    def install(self, root: Path) -> str:
        hp = root / ".agents" / "hooks.json"
        hooks = load_config(hp)
        # Antigravity 的 hooks.json 顶层按 hook 名分块；只覆写 agent-docs 这一块，保留用户的其他 hook。
        # 执行时的工作目录是 hooks.json 所在目录（.agents/），因此相对路径从 ../ 回到项目根。
        # 生命周期事件直接列 handler；PreToolUse 要包一层 matcher。
        block = {}
        for event, (sub, matcher) in self.EVENTS.items():
            h = {"type": "command", "command": hook_command("../", self.name, sub), "timeout": 60}
            block[event] = [{"matcher": matcher, "hooks": [h]}] if matcher else [h]
        hooks[self.HOOK_NAME] = block
        save_config(hp, hooks)
        return ".agents/hooks.json（SessionStart、PreToolUse:read_file、Stop）"

    def dropped(self, root: Path) -> bool:
        hp = root / ".agents" / "hooks.json"
        try:
            return hp.exists() and self.HOOK_NAME not in load_config(hp)
        except ConfigError:
            return False

    def uninstall(self, root: Path) -> str:
        hp = root / ".agents" / "hooks.json"
        hooks = load_config(hp)
        if hooks.pop(self.HOOK_NAME, None) is None:
            return "没有装，跳过"
        return finish_uninstall(root, hp, hooks)

    @staticmethod
    def _is_continuation(root: Path, sid: str, payload: dict) -> bool:
        """这次 Stop 是不是我们上一次拦下后的续跑。实测 continuationActive 续跑时仍是 False，
        可靠的是 executionNum（同一对话每次执行 +1）：上次在 N 拦下，这次是 N+1 就是续跑。"""
        if payload.get("continuationActive"):
            return True
        n = payload.get("executionNum")
        if not isinstance(n, int):
            return False
        if not sid or not (root / ".agentdocs.git").is_dir():
            return n > 0   # 记不了会话：宁可少拦，不能死循环
        _, data = _sessions(root)
        return (data.get(sid) or {}).get("blocked_at") == n - 1

    @staticmethod
    def _remember_block(root: Path, sid: str, payload: dict) -> bool:
        """记下在第几次执行拦的；返回能不能拦（该记却存不下就别拦，否则下次认不出续跑，会一直拦下去）。"""
        n = payload.get("executionNum")
        if not sid or not isinstance(n, int) or not (root / ".agentdocs.git").is_dir():
            return True
        sf, data = _sessions(root)
        data.setdefault(sid, {})["blocked_at"] = n
        return _save_sessions(sf, data)

    def handle(self, event: str, root: Path, payload: dict) -> int:
        # 输出一律 ASCII 转义：Windows 上 hook 的管道可能按 GBK 解码
        sid = str(payload.get("conversationId") or "")
        if event == "pre-read":
            tc = payload.get("toolCall") or {}
            args = tc.get("args") or {}
            reason = None
            if args.get("StartLine") is None and args.get("EndLine") is None:
                reason = pre_read_reason(root, sid, str(args.get("Path") or args.get("AbsolutePath") or ""), "antigravity")
            print(json.dumps({"decision": "deny", "reason": reason} if reason else {"decision": "allow"}))
            return 0
        if event == "session-start":
            session_begin(root, sid)
            ctx = state_context(root)
            if ctx:
                print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": ctx}}]}))
            else:
                print("{}")
            return 0
        if event == "stop":
            reason_code = payload.get("terminationReason")
            if (reason_code and reason_code != "NO_TOOL_CALL") or payload.get("fullyIdle") is False:
                print(json.dumps({"decision": "allow"}))
                return 0
            errors = guard(root, f"auto: Antigravity 回合结束 {date.today().isoformat()}")
            if not self._is_continuation(root, sid, payload):   # 续跑那一回合照常校验 + 快照，但不再拦，避免死循环
                reason = ("agent-docs 文档检查未通过，按 AGENTS.md 的收尾协议修好再结束：\n" + "\n".join("- " + e for e in errors)
                          if errors else session_nudge(root, sid))
                if reason and self._remember_block(root, sid, payload):
                    print(json.dumps({"decision": "continue", "reason": reason}))
                    return 0
            print(json.dumps({"decision": "allow"}))
            return 0
        print(f"antigravity：未知事件 {event}", file=sys.stderr)
        return 2


# ---------------------------------------------------------------- git（兜底：任何会 commit 的工具和人）

@register
class GitPreCommit(Harness):
    name = "git"
    summary = "git pre-commit：拒绝把文档提交进主仓库；校验通过就顺便快照"

    reads_stdin = False

    def detect(self, root: Path) -> bool:
        return (root / ".git").exists()

    # git worktree 里没有文档和工具（它们不进主仓库），用主工作区那份；哪都找不到就放行，不能让人提交不了
    SCRIPT = f"""#!/bin/sh
# agent-docs：受管文档不进主仓库；顺便给文档做快照
top=$(git rev-parse --show-toplevel)
tool="$top/{TOOL_REL}"
[ -f "$tool" ] || tool="$(dirname "$(git rev-parse --git-common-dir)")/{TOOL_REL}"
[ -f "$tool" ] || exit 0
for py in python python3 py; do
  "$py" -c '{MIN_PYTHON}' >/dev/null 2>&1 && exec "$py" "$tool" -C "$top" hook git pre-commit
done
echo "agent-docs：找不到 Python 3.9+，这次提交没有检查文档" >&2
"""
    ADD_LINE = f"python {TOOL_REL} hook git pre-commit || exit 1"

    @staticmethod
    def _file(root: Path) -> tuple[Path | None, bool]:
        """(pre-commit 的路径, 是不是用户用 core.hooksPath 指定的目录)；不是 git 仓库时路径为 None。"""
        r = run(["git", "rev-parse", "--git-path", "hooks"], root)
        if r.returncode != 0:
            return None, False
        custom = bool(run(["git", "config", "core.hooksPath"], root).stdout.strip())
        return (root / r.stdout.strip()).resolve() / "pre-commit", custom

    @classmethod
    def _state(cls, pc: Path) -> str:
        """none 没有；ours 整个文件都是 agent-docs 写的；mixed 用户的脚本里接了一行我们的；foreign 与我们无关。"""
        if not pc.exists():
            return "none"
        code = [l.strip() for l in read_doc(pc).splitlines() if l.strip() and not l.lstrip().startswith("#")]
        ours = {l.strip() for l in cls.SCRIPT.splitlines()}
        old = re.compile(r'exec python "[^"]*agentdocs\.py" (hook git )?pre-commit')   # 0.5 及以前只有这一行
        if code and all(l in ours or old.fullmatch(l) for l in code):
            return "ours"
        return "mixed" if any(OUR_HOOK_RE.search(l) for l in code) else "foreign"

    def install(self, root: Path) -> str:
        pc, custom = self._file(root)
        if pc is None:
            return "不是 git 仓库，跳过"
        state = self._state(pc)
        if state == "mixed":
            return "你自己的 pre-commit 里已经接了 agent-docs，没有改动"
        if custom:
            return f"设置了 core.hooksPath（{pc.parent}），未安装；请在那里的 pre-commit 里加一行：{self.ADD_LINE}"
        if state == "foreign":
            return f"已有别的 pre-commit，未覆盖；请手动在其中加一行：{self.ADD_LINE}"
        write_text(pc, self.SCRIPT)
        pc.chmod(0o755)
        return ".git/hooks/pre-commit"

    def uninstall(self, root: Path) -> str:
        pc, custom = self._file(root)
        state = self._state(pc) if pc else "none"
        if state == "mixed" or (custom and state == "ours"):
            return f"{pc} 是你自己的脚本，请手动删掉里面调用 {TOOL_REL} 的那一行"
        if state != "ours":
            return "没有装，跳过"
        pc.unlink()
        return "已移除 .git/hooks/pre-commit"

    def handle(self, event: str, root: Path, payload: dict) -> int:
        if event != "pre-commit":
            print(f"git：未知事件 {event}", file=sys.stderr)
            return 2
        bad = rejected_staged(root)
        if bad:
            if docs_tracked(root):
                print("agent-docs：这些本地私有文件不进主仓库（track-docs on 也一样），以下文件被拒绝提交：")
                for b in bad:
                    print("  - " + b)
                print("处理：git restore --staged -- " + quote_paths(bad))
                return 1
            print("agent-docs：受管文档不进主仓库，以下文件被拒绝提交：")
            for b in bad:
                print("  - " + b)
            print(f"处理：git restore --staged -- {quote_paths(managed_roots(bad))}（文档版本由 .agentdocs.git 管）")
            return 1
        # 文档有问题、快照存不进去，都不拦主仓库的提交；存不进去时说一声，免得一直没有快照却没人知道
        for e in guard(root, "auto: 主仓库提交时快照"):
            if e.startswith("快照失败"):
                print(f"agent-docs：{e}（不影响这次提交）", file=sys.stderr)
        return 0


# 关掉了什么记在这个文件里（一行一个：harness 名，或 handoff），sync / 重跑 init 照着跳过；和文档一起快照、随 track-docs 提交
DISABLED_REL = ".agents/agentdocs/disabled"
HANDOFF = "handoff"
# 两份 handoff 技能，和用来确认"这份是 agent-docs 生成的"的字样（用户可能有自己的同名技能）
HANDOFF_FILES = {".agents/skills/handoff/SKILL.md": TOOL_REL, ".claude/skills/handoff/SKILL.md": ".agents/skills/handoff/SKILL.md"}


def disabled(root: Path) -> set[str]:
    return {bare(l) for l in raw_lines(read_raw(root / DISABLED_REL)) if bare(l) and not l.startswith("#")}


def set_disabled(root: Path, names: set[str]) -> None:
    p = root / DISABLED_REL
    if names == disabled(root):
        return
    if names:
        write_text(p, "# 用 uninstall-hooks 关掉的，sync 不会装回来；要装回：install-hooks --only 名字\n" + "\n".join(sorted(names)) + "\n")
    else:
        p.unlink()


def install_hooks(root: Path, only: list[str] | None = None, keep_off: bool = False) -> bool:
    """keep_off（sync 用）：关掉过的、用户手动删过的不装回来；用户直接跑 install-hooks 就是要装。
    返回是否全部装上；某个工具的配置读不懂只跳过它，不影响其他的。"""
    ok, off = True, disabled(root)
    for name, h in HARNESSES.items():
        if only is not None and name not in only:
            continue
        if keep_off and (name in off or h.dropped(root)):
            why = "已用 uninstall-hooks 关掉" if name in off else "配置里的 agent-docs 条目被手动删过"
            print(f"[{name}] {why}，跳过（要装回：install-hooks --only {name}）")
            continue
        if only is None and not h.detect(root):
            print(f"[{name}] 未检测到，跳过")
            continue
        try:
            print(f"[{name}] {h.install(root)}")
            off.discard(name)
        except ConfigError as e:
            ok = False
            print(f"[{name}] {e}")
    set_disabled(root, off)
    return ok


# 开工第一步的写法：有没有 hooks 都成立。AGENTS.md 模板用的就是它
CONTEXT_STEP = (f"上下文里已有「agent-docs 自动注入」的内容就直接用，没有就**先跑** `python {TOOL_REL} context`："
                "给出 [STATE.md](docs/state/STATE.md)（含「目标与总体规划」）、最近几条决策和实时 git 信息")
SNAPSHOT_NOTE = "装了 hooks 的工具每回合结束自动快照，主仓库每次 commit 也会快照，没装 hooks 的在收尾时手动 snapshot"
# 旧版模板里只有装着 hooks 才成立的原话 → 换成什么。用户改写过的不动，只列出来
STALE_WORDING = [
    ("Claude Code / Antigravity 开会话时自动注入 [STATE.md](docs/state/STATE.md)（含「目标与总体规划」）、最近几条决策和实时 git 信息；"
     f"**其他工具先跑** `python {TOOL_REL} context`", CONTEXT_STEP),
    ("（Claude Code / Antigravity 会自动注入）", ""),
    ("（Claude Code 会自动注入）", ""),
    ("Claude Code / Antigravity 每回合结束自动快照，主仓库每次 commit 也会快照，其他工具在收尾时手动 snapshot", SNAPSHOT_NOTE),
]
HANDOFF_LINE = "- 收尾可用项目技能 `handoff`"


def fix_wording(root: Path, hooks: bool, handoff: bool) -> None:
    """卸掉之后，把 AGENTS.md 等入口里不再成立的话改对；认不准的列出行号，请用户改。"""
    left = []
    for rel in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "docs/meta/maintenance.md"):
        p = root / rel
        text = new = read_raw(p)
        if hooks:
            for old, now in STALE_WORDING:
                new = new.replace(old, now)
        if handoff:
            new = "".join(l for l in raw_lines(new) if bare(l) != HANDOFF_LINE)
        if new != text:
            write_raw(p, new)
            print(f"{rel}：改掉了卸载后不再成立的说法")
        claim = "|".join([r"(?:Claude|Codex|Antigravity).*自动(?:注入|快照)"] * hooks + [r"\bhandoff\b"] * handoff)
        left += [f"{rel}:{n}  {bare(l)[:80]}" for n, l in enumerate(raw_lines(new), 1) if claim and re.search(claim, l)]
    if left:
        print("这几行可能还在说已经卸掉的东西，请看一眼：\n  " + "\n  ".join(left))


def uninstall_hooks(root: Path, only: list[str] | None, handoff: bool) -> int:
    saved = ""
    if (root / ".agentdocs.git").exists():
        try:
            commit(root, f"uninstall-hooks {AUTO_SAVE}")
            saved = dgit(root, "rev-parse", "--short", "HEAD").stdout.strip()
        except SnapshotError as e:
            print(e)
    ok, off = True, disabled(root)
    names = [n for n in HARNESSES if only is None or n in only]
    for name in names:
        try:
            print(f"[{name}] {HARNESSES[name].uninstall(root)}")
            off.add(name)
        except ConfigError as e:
            ok = False
            print(f"[{name}] {e}")
    if handoff:
        off.add(HANDOFF)
        for rel, mark in HANDOFF_FILES.items():
            p = root / rel
            if not p.exists():
                continue
            if mark not in read_doc(p):
                print(f"[handoff] {rel} 不是 agent-docs 生成的，没动")
            elif not saved:
                ok = False
                print(f"[handoff] 没有快照兜底，没删 {rel}；修好快照再跑一次，或自己删")
            else:
                remove_file(root, p)
                print(f"[handoff] 已删除 {rel}（要找回：restore {rel} {saved}）")
    if (root / DISABLED_REL).parent.is_dir():   # 工具已经被整个删掉的项目，不再给它留文件
        set_disabled(root, off)
    fix_wording(root, bool({"claude", "antigravity"} & set(names)), handoff)
    if saved:
        guard(root, "uninstall-hooks")   # 收尾快照；文档本来就有问题时不快照，也不算卸载失败
    print("已关闭，sync 不会再装回来；新开的会话起生效。要装回：install-hooks [--only 名字]" if ok
          else "没有全部关掉：按上面的说明处理后再跑一次")
    return 0 if ok else 1


# ================================================================ check

def _skipped(rel: Path) -> bool:
    """依赖、虚拟环境、.obsidian 之类的点目录：不是我们的文档，不查。"""
    return any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts)


def iter_md(root: Path) -> list[Path]:
    found: set[Path] = set()
    for rel in managed():
        target = root / rel
        if target.is_file() and target.suffix == ".md":
            found.add(target)
        elif target.is_dir():
            for p in target.rglob("*.md"):
                if not _skipped(p.relative_to(target)):
                    found.add(p)
    return sorted(found)


def local_links(text: str) -> list[tuple[str, str]]:
    """正文（去掉代码块和行内代码）里指向本地文件的链接：[(原文, 去掉 #锚点的路径)]。"""
    lines = lines_of(text)
    body = "\n".join(l for l, code in zip(lines, fenced(lines)) if not code)
    out = []
    for angled, plain in LINK_RE.findall(re.sub(r"`[^`\n]*`", "", body)):
        target = angled or plain
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", target):   # http: / mailto: …；单个字母是 Windows 盘符
            continue
        path = target.split("#", 1)[0]
        if path:
            out.append((target, path))
    return out


def link_file(base: Path, path: str) -> Path:
    """链接指向哪个文件：先按字面找，找不到再按 URL 解码（空格和中文常写成 %20、%E4…）。"""
    p = base / path
    return p if p.exists() else base / unquote(path)


def _is_sub_index(p: Path) -> bool:
    stem = p.stem.lower()
    return stem == "index" or stem.startswith("archive")


def _collect_registered(area: Path, index: Path) -> set[Path]:
    area_resolved = area.resolve()
    registered: set[Path] = set()
    visited: set[Path] = set()
    queue: list[Path] = [index.resolve()]
    while queue:
        cur = queue.pop(0)
        if cur in visited or not cur.is_file():
            continue
        visited.add(cur)
        for _, path in local_links(read_doc(cur)):
            resolved = link_file(cur.parent, path).resolve()
            if resolved == area_resolved or area_resolved in resolved.parents:
                registered.add(resolved)
                if resolved.is_file() and resolved.suffix == ".md" and _is_sub_index(resolved) and resolved not in visited:
                    queue.append(resolved)
    return registered


def check(root: Path) -> list[str]:
    errors: list[str] = []
    for f in iter_md(root):
        rel = f.relative_to(root).as_posix()
        try:
            f.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"编码不是 UTF-8：{rel}（另存为 UTF-8）")
            continue
        for target, path in local_links(read_doc(f)):
            if not link_file(f.parent, path).exists():
                errors.append(f"死链：{rel} → {target}")

    agents_path = root / "AGENTS.md"
    agents = read_doc(agents_path) if agents_path.exists() else ""
    agents += unquote(agents)   # 路由表里的目录名可能写成 %E4…
    docs = root / "docs"
    for area in sorted(p for p in docs.iterdir() if p.is_dir() and not _skipped(Path(p.name))) if docs.is_dir() else []:
        index = area / "INDEX.md"
        if not index.exists():
            errors.append(f"缺 INDEX：docs/{area.name}/INDEX.md")
            continue
        if f"docs/{area.name}/" not in agents:
            errors.append(f"AGENTS.md 路由表未提到 docs/{area.name}/")
        registered = _collect_registered(area, index)
        for md in sorted(area.rglob("*.md")):
            if _skipped(md.relative_to(area)):
                continue
            if md != index and md.resolve() not in registered:
                rel = md.relative_to(area).as_posix()
                errors.append(f"未登记：docs/{area.name}/{rel} 不在 docs/{area.name}/INDEX.md")
        n = len(lines_of(read_doc(index)))
        if n > INDEX_LIMIT:
            errors.append(f"超长：docs/{area.name}/INDEX.md {n} 行 > {INDEX_LIMIT}")

    for rel, limit in LIMITS.items():
        p = root / rel
        if not p.exists():
            errors.append(f"缺文件：{rel}")
        elif (n := len(lines_of(read_doc(p)))) > limit:
            errors.append(f"超长：{rel} {n} 行 > {limit}")

    if (root / ".git").exists() and docs_tracked(root):
        private = tracked_private(root)
        if private:
            errors.append("主仓库跟踪了本地私有文件（track-docs on 也不能提交）：" + ", ".join(private[:5])
                          + f" → 在主仓库执行 git rm -r --cached -- {quote_paths(private[:5])}")
    elif (root / ".git").exists():
        tracked = git_paths(root, "ls-files", "-z", "--", *managed())
        if tracked:
            errors.append("主仓库仍跟踪受管文档（文档不进主 git）：" + ", ".join(tracked[:5])
                          + ("…" if len(tracked) > 5 else "")
                          + f" → 在主仓库执行 git rm -r --cached -- {quote_paths(managed_roots(tracked))}")
    return errors


# ================================================================ snapshot / restore

class SnapshotError(Exception):
    """.agentdocs.git 打不开、被占用或写不进去。只影响快照，不能连累主仓库的提交，也绝不自动删它。"""

    def __init__(self, root: Path, r: subprocess.CompletedProcess):
        gd = root / ".agentdocs.git"
        detail = " ".join((r.stderr or r.stdout).split()) or f"git 退出码 {r.returncode}"
        lock = re.search(r"\.agentdocs\.git[/\\]([^'\"]*?\.lock)\b", r.stderr)
        if lock:
            detail = f"文档仓库被锁住了（.agentdocs.git/{lock.group(1)}）"
            how = "有别的 git 正在用它，或上次中断留下了锁；确认没有别的 git 在跑，就删掉这个文件再试"
        else:
            how = (f'先看 git --git-dir="{gd}" fsck；修不好就把 .agentdocs.git 挪到项目外面留底（历史还在里面），'
                   "再跑 snapshot 会新建一个")
        super().__init__(f"快照失败：{detail}。{how}")


# 快照要逐字节存、逐字节还原：主仓库的 .gitattributes（换行转换、LFS 等 filter）不能作用到文档仓库
DOC_ATTRIBUTES = "* -text !eol !ident !filter !working-tree-encoding\n"
LOCK_TRIES, LOCK_WAIT = 6, 0.4   # 几个会话同时收尾会抢同一把锁：等一会儿再试，共约 2 秒


def ensure_docrepo(root: Path) -> None:
    gd = root / ".agentdocs.git"
    if dgit(root, "rev-parse", "--git-dir").returncode != 0:
        # 还没有，或只建到一半、丢了 HEAD：对已有仓库再跑 git init 只补缺的文件，不动已有的提交
        r = run(["git", "init", "--bare", "-q", str(gd)], root, env=clean_env())
        if r.returncode == 0:
            r = dgit(root, "rev-parse", "--git-dir")
        if r.returncode != 0:
            raise SnapshotError(root, r)
        for k, v in [("core.bare", "false"), ("status.showUntrackedFiles", "no"), ("core.autocrlf", "false")]:
            dgit(root, "config", k, v)
        (gd / "description").write_text("agent-docs 本地文档仓库：不推送到任何远端\n", encoding="utf-8")
        heads = dgit(root, "for-each-ref", "--format=%(refname)", "refs/heads").stdout.split()
        if len(heads) == 1:   # 补出来的 HEAD 可能指向别的默认分支名，接回原来的历史
            dgit(root, "symbolic-ref", "HEAD", heads[0])
    attrs = gd / "info" / "attributes"
    if read_raw(attrs) != DOC_ATTRIBUTES:
        write_raw(attrs, DOC_ATTRIBUTES)


def _dgit_write(root: Path, *args: str) -> subprocess.CompletedProcess:
    for i in range(LOCK_TRIES):
        r = dgit(root, *args)
        if r.returncode == 0 or ".lock" not in r.stderr:
            break
        if i < LOCK_TRIES - 1:
            time.sleep(LOCK_WAIT)
    return r


def commit(root: Path, msg: str) -> str:
    """把受管路径提交到文档仓库；返回 commit 摘要，无变化返回空串。存不了抛 SnapshotError。"""
    ensure_docrepo(root)
    tracked = dgit(root, "ls-files", "-z").stdout.split("\0")
    paths = [p for p in managed() if (root / p).exists() or any(t == p or t.startswith(p + "/") for t in tracked)]
    if not paths:
        return ""
    r = _dgit_write(root, "add", "-f", "-A", "--", *paths)
    if r.returncode != 0:
        raise SnapshotError(root, r)
    if dgit(root, "diff", "--cached", "--quiet").returncode == 0:
        return ""
    # 没配过 git 身份的机器（新电脑、云端容器）也要能快照；签名和 hook 都用不着
    who = [] if dgit(root, "var", "GIT_COMMITTER_IDENT").returncode == 0 else \
        ["-c", "user.name=agent-docs", "-c", "user.email=agent-docs@localhost"]
    r = _dgit_write(root, *who, "commit", "-q", "--no-verify", "--no-gpg-sign", "-m", msg.strip() or "snapshot")
    if r.returncode != 0:
        if dgit(root, "diff", "--cached", "--quiet").returncode == 0:
            return ""   # 另一个会话刚把同样的内容提交了
        raise SnapshotError(root, r)
    return dgit(root, "log", "-1", "--format=%h %s").stdout.strip()


def snapshot(root: Path, msg: str) -> int:
    errors = check(root)
    if errors:
        print_errors(errors)
        print("未快照：先修好上面的问题")
        return 1
    try:
        done = commit(root, msg)
    except SnapshotError as e:
        print(e)
        return 1
    print(f"已快照：{done}" if done else "文档检查通过；与上次快照相比无变化")
    return 0


AUTO_SAVE = "前自动保存"   # 出现在提交说明里 = 改动之前顺手存的，不是"正常"快照


def restore(root: Path, path: str, rev: str | None) -> int:
    if not (root / ".agentdocs.git").exists():
        print("还没有快照")
        return 1
    try:
        ensure_docrepo(root)
    except SnapshotError as e:
        print(e)
        return 1
    if rev is None:  # 默认：最近一次"正常"快照，跳过 restore 等操作之前自动保存的那些
        for line in dgit(root, "log", "--format=%H\t%s").stdout.splitlines():
            h, _, subj = line.partition("\t")
            if AUTO_SAVE not in subj:
                rev = h
                break
        else:
            print("还没有快照")
            return 1
    full = dgit(root, "rev-parse", "--verify", f"{rev}^{{commit}}")
    if full.returncode != 0:
        print(f"找不到版本 {rev}；用 log 查看")
        return 1
    sha = full.stdout.strip()
    try:
        saved = commit(root, f"restore {AUTO_SAVE}（将恢复 {path} 到 {sha[:7]}）")
    except SnapshotError as e:
        print(f"当前内容存不下来，没有恢复，文件没动。{e}")
        return 1
    r = _dgit_write(root, "checkout", sha, "--", path)
    if r.returncode != 0:
        print(r.stderr.strip())
        return 1
    print(f"已把 {path} 恢复到 {sha[:7]}" + (f"；恢复前的内容存在 {saved.split()[0]}" if saved else ""))
    return 0


# ================================================================ init / sync / install-skill（只用本体）

def require_home(cmd: str) -> bool:
    if is_project_copy() or not TEMPLATES.is_dir():
        print(f"{cmd} 只能用技能包里的本体运行（旁边要有 assets/project/）："
              f"python <{SKILL_NAME} 技能目录>/scripts/agentdocs.py -C 项目 {cmd}")
        return False
    return True


def parse_version(v: str | None) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v or "0"))


def render(text: str, **kw: str) -> str:
    for k, v in kw.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def ensure_gitignore(root: Path) -> None:
    """让 .gitignore 和当前模式一致。只动 agent-docs 自己的行，其余内容、顺序、换行符都不变；幂等。"""
    gi = root / ".gitignore"
    text = read_raw(gi)
    nl = eol_of(text)
    tracked = docs_tracked(root)
    header, wanted = (TRACKED_IGNORE_HEADER, TRACKED_IGNORE) if tracked else (UNTRACKED_IGNORE_HEADER, ignore_lines())
    other_header = UNTRACKED_IGNORE_HEADER if tracked else TRACKED_IGNORE_HEADER
    known = set(ignore_lines()) | set(TRACKED_IGNORE)
    drop = known - set(TRACKED_IGNORE) if tracked else set()   # track-docs on：这些行写在哪都要去掉，否则文档提交不进去
    lines = raw_lines(text)
    before = [bare(l) for l in lines]
    if not (set(wanted) - set(before)) and other_header not in before and not (drop & set(before)):
        return
    # 拆掉原来的块（标题 + 紧跟着的已知行），在原位置写回新的；没有旧块就追加到末尾
    kept: list[str] = []
    slot, in_block = None, False
    for line, b in zip(lines, before):
        in_block = b in (header, other_header) or (in_block and b in known)
        if in_block:
            slot = len(kept) if slot is None else slot
        elif b not in drop:
            kept.append(line)
    have = {bare(l) for l in kept}
    block = [l + nl for l in [header] + [w for w in wanted if w not in have]]
    if slot is None:
        slot = len(kept)
        block = [nl] + block if kept else block
    if slot and not kept[slot - 1].endswith("\n"):
        kept[slot - 1] += nl
    write_raw(gi, "".join(kept[:slot] + block + kept[slot:]))
    after = {bare(l) for l in kept + block}
    added = [w for w in wanted if w not in before]
    removed = [l for l in dict.fromkeys(before) if l in known and l not in after]
    if added:
        print(".gitignore：加入 " + " ".join(added))
    if removed:
        print(".gitignore：去掉 " + " ".join(removed))


def swap_rule(root: Path, old_prefix: str, new_line: str) -> bool:
    """把 AGENTS.md §3 里关于"文档进不进主仓库"的那一行换成新模式的写法。"""
    p = root / "AGENTS.md"
    if not p.exists():
        return False
    lines = raw_lines(read_raw(p))
    hit = [i for i, l in enumerate(lines) if bare(l).startswith(old_prefix)]
    if not hit:
        return False
    for i in hit:
        old = bare(lines[i])
        if old not in (RULE_UNTRACKED, RULE_TRACKED):   # 用户在这行里加过话：打印出来，别悄悄丢掉
            print("AGENTS.md：原来那行被改写过，已整行换掉，原文是：\n  " + old)
        lines[i] = lines[i].replace(old, new_line)
    write_raw(p, "".join(lines))
    return True


def still_ignored(root: Path) -> list[str]:
    """track-docs on 之后仍被别的忽略规则（用户自己的 .gitignore、全局忽略文件…）挡着、提交不进去的文档。"""
    if not (root / ".git").exists():
        return []
    files = [p.relative_to(root).as_posix() for p in iter_md(root)] + [TOOL_REL, TRACK_MARK_REL, ".claude/settings.json"]
    # -v 的输出每 4 段一组：规则所在文件、行号、规则、路径；以 ! 开头的规则是"不忽略"
    parts = run(["git", "check-ignore", "-v", "-z", "--stdin"], root, stdin="\0".join(files)).stdout.split("\0")
    return [f"{path}（{src}:{line} 的 {pat}）" for src, line, pat, path in zip(*[iter(parts)] * 4) if not pat.startswith("!")]


def track_docs(root: Path, mode: str) -> int:
    on = docs_tracked(root)
    if mode == "status":
        print("track-docs on：文档随主仓库提交（只用于私有仓库）" if on else "track-docs off：文档不进主仓库（默认）")
        return 0
    if not (root / TOOL_REL).exists() and not (root / ".agentdocs.git").exists():
        print(f"{root} 还没有初始化；先用 init")
        return 1
    if on != (mode == "on"):
        try:
            commit(root, f"track-docs {mode} {AUTO_SAVE}")   # 下面要改 AGENTS.md
        except SnapshotError as e:
            print(e)
    if mode == "on":
        write_text(root / TRACK_MARK_REL,
                   "本项目的 agent 文档随主仓库提交（agent-docs track-docs on）。只用于 GitHub 私有仓库。\n"
                   "转公开前：先运行 python .agents/agentdocs/agentdocs.py track-docs off，\n"
                   "再把 AGENTS.md、CLAUDE.md、GEMINI.md、docs/、.agents/、.claude/ 从主仓库全部历史里清掉，\n"
                   "并审查密钥、个人信息、大文件和第三方内容，经用户确认后才能公开。\n")
        ensure_gitignore(root)
        if swap_rule(root, RULE_UNTRACKED_PREFIX, RULE_TRACKED):
            print("AGENTS.md：规则改为「文档随私有仓库提交，转公开前必须先审查」")
        elif not any(bare(l).startswith(RULE_TRACKED_PREFIX) for l in raw_lines(read_raw(root / "AGENTS.md"))):
            print("AGENTS.md：没找到「文档不进主 git 仓库」那一行，请手动在 §3 加上：\n  " + RULE_TRACKED)
        ignored = still_ignored(root)
        if ignored:
            print("注意：这些文档还被别的规则忽略着，提交不进去，请自己改那条规则：\n  "
                  + "\n  ".join(ignored[:10]) + ("\n  …" if len(ignored) > 10 else ""))
        print("已开启 track-docs：文档可以随主仓库提交。这个仓库只能是私有的；转公开前先 track-docs off 并清理历史")
        return 0
    # off
    mark = root / TRACK_MARK_REL
    if mark.exists():
        mark.unlink()
    ensure_gitignore(root)
    untrack_managed(root)
    if swap_rule(root, RULE_TRACKED_PREFIX, RULE_UNTRACKED):
        print("AGENTS.md：规则改回「文档不进主 git 仓库」")
    print("已关闭 track-docs：文档不再进主仓库" if on else "track-docs 本来就是 off")
    if (root / ".git").exists() and run(["git", "log", "-1", "--all", "--format=%h", "--", *managed()], root).stdout.strip():
        print("注意：主仓库的历史提交里仍有这些文档，公开前要重写历史（如 git filter-repo --invert-paths "
              + " ".join(f"--path {p}" for p in [*CORE_MANAGED, ".claude", ".codex/hooks.json"]) + "），或另建一个干净的仓库")
    return 0


def copy_tool(root: Path) -> None:
    tool = root / TOOL_REL
    old = None
    if tool.exists():
        m = re.search(r'^VERSION = "([^"]+)"', read_doc(tool), re.M)
        old = m.group(1) if m else "0.1（无版本号）"
        if tool.read_bytes() == HERE.read_bytes():
            print(f"工具副本：已是最新（{VERSION}）")
            return
        # 同一台机器上可能装着好几份技能包（各 harness 一份），别让旧的那份把项目降级
        if parse_version(old) > parse_version(VERSION):
            print(f"工具副本：项目里是 {old}，比这份本体（{VERSION}，{HERE}）新，未覆盖；"
                  f"先用新版更新技能：install-skill")
            return
    tool.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE, tool)
    print(f"工具副本：{TOOL_REL}" + (f"（{old} → {VERSION}）" if old else f"（{VERSION}）"))


def untrack_managed(root: Path) -> None:
    if not (root / ".git").exists() or docs_tracked(root):
        return
    if not run(["git", "ls-files", "--", *managed()], root).stdout.strip():
        return
    # -f 只作用于索引（--cached），工作区文件不动
    r = run(["git", "rm", "-r", "--cached", "-f", "-q", "--ignore-unmatch", "--", *managed()], root)
    print("主仓库：已取消跟踪受管文档（本地文件保留，历史提交里仍有）" if r.returncode == 0
          else "主仓库取消跟踪失败：" + r.stderr.strip())


def init(root: Path, name: str) -> int:
    if not require_home("init"):
        return 1
    today = date.today().isoformat()
    again, off = (root / TOOL_REL).exists(), disabled(root)
    for src in sorted(TEMPLATES.rglob("*.tmpl")):
        rel = src.relative_to(TEMPLATES).as_posix()[:-len(".tmpl")]
        p = root / rel
        if HANDOFF in off and rel in HANDOFF_FILES:
            continue
        if p.exists():
            print(f"已存在，跳过：{rel}")
            continue
        write_text(p, render(src.read_text(encoding="utf-8"), name=name, today=today, tool=TOOL_REL))
        print(f"新建：{rel}")
    copy_tool(root)
    ensure_gitignore(root)
    untrack_managed(root)
    try:
        ensure_docrepo(root)   # 就算下面的校验没过、没有第一次快照，仓库也要先建好
    except SnapshotError as e:
        print(e)
    install_hooks(root, keep_off=again)
    return snapshot(root, f"init {today}")


def sync(root: Path) -> int:
    if not require_home("sync"):
        return 1
    if not (root / ".agentdocs.git").exists() and not docs_tracked(root):   # track-docs on 的项目克隆下来时没有它，照样能 sync
        print(f"{root} 还没有初始化（没有 .agentdocs.git）；用 init")
        return 1
    copy_tool(root)
    ensure_gitignore(root)
    untrack_managed(root)
    install_hooks(root, keep_off=True)
    return snapshot(root, f"sync agent-docs {VERSION}")


def is_our_skill(d: Path) -> bool:
    sk = d / "SKILL.md"
    if not sk.exists():
        return d.is_dir() and not any(d.iterdir())
    head = read_doc(sk)[:500]
    return re.search(rf"^name:\s*{re.escape(SKILL_NAME)}\s*$", head, re.M) is not None


def is_link(p: Path) -> bool:
    """符号链接，或 Windows 的目录联接（Path.is_junction 要 Python 3.12 才有，所以自己看重解析标记）。"""
    try:
        return p.is_symlink() or getattr(os.lstat(p), "st_reparse_tag", 0) == 0xA0000003   # IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def copy_skill(skills_dir: Path) -> str:
    """把整个技能包复制到 skills_dir/agent-docs-init；已有的旧版（包括 0.2 只有一个 SKILL.md 的）整体替换。"""
    dst = skills_dir / SKILL_NAME
    if is_link(dst) and not dst.exists():
        dst.unlink()
    target = dst.resolve() if (dst.exists() and is_link(dst)) else dst
    if target.exists() and target.resolve() == SKILL_DIR.resolve():
        return f"{dst}：就是这份本体，跳过"
    if target.exists() and not is_our_skill(target):
        return f"{dst}：已有同名的别的技能，未覆盖"
    if target.exists():
        installed = target / "scripts" / "agentdocs.py"
        if installed.exists():
            m = re.search(r'^VERSION = "([^"]+)"', read_doc(installed), re.M)
            if m and parse_version(m.group(1)) > parse_version(VERSION):
                return f"{dst}：已装的是更新的 {m.group(1)}，未覆盖"
    # 先完整复制到旁边再换上去：中途失败（磁盘满、旧目录被占用）时，原来那份还是好的
    new, old = (target.with_name(f".{SKILL_NAME}.{kind}-{os.getpid()}") for kind in ("new", "old"))
    try:
        shutil.copytree(SKILL_DIR, new, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        if target.exists():
            target.rename(old)
        try:
            new.rename(target)
        except OSError:
            if old.exists():
                old.rename(target)
            raise
    except OSError as e:
        return f"{dst}：没装成，原来的内容没动（{e}）"
    finally:
        shutil.rmtree(new, ignore_errors=True)
        if target.exists():   # 万一旧的没能挪回原位，就留着它，别删掉唯一的一份
            shutil.rmtree(old, ignore_errors=True)
    suffix = f" -> {target}" if target != dst else ""
    return f"{dst}{suffix}（{VERSION}）"


def install_skill(targets: list[str] | None, dirs: list[str]) -> int:
    if not require_home("install-skill"):
        return 1
    if targets is None:
        targets = [] if dirs else DEFAULT_SKILL_TARGETS
    failed = False
    for label, base in [(t, Path(SKILL_TARGETS[t][0]).expanduser()) for t in targets] + \
                       [("dir", Path(d).expanduser().resolve()) for d in dirs]:
        result = copy_skill(base)
        failed |= "没装成" in result
        print(f"[{label}] {result}")
    print("新装的技能一般要新开会话才能被发现")
    return 1 if failed else 0


# ================================================================ main

def print_errors(errors: list[str]) -> None:
    print(f"文档检查：{len(errors)} 个问题")
    for e in errors:
        print("  - " + e)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="agentdocs", description=f"agent-docs {VERSION}")
    ap.add_argument("-C", dest="root", help="项目根目录")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--name")
    sub.add_parser("check")
    sub.add_parser("context")
    p = sub.add_parser("toc"); p.add_argument("path", nargs="?"); p.add_argument("--depth", type=int, default=3)
    p = sub.add_parser("find"); p.add_argument("query"); p.add_argument("path", nargs="?")
    p = sub.add_parser("show"); p.add_argument("path"); p.add_argument("section", nargs="?")
    p = sub.add_parser("snapshot"); p.add_argument("-m", default=f"snapshot {date.today().isoformat()}")
    p = sub.add_parser("log"); p.add_argument("path", nargs="?")
    p = sub.add_parser("restore"); p.add_argument("path"); p.add_argument("rev", nargs="?")
    p = sub.add_parser("install-hooks"); p.add_argument("--only", help="逗号分隔，如 claude,antigravity,git")
    p = sub.add_parser("uninstall-hooks"); p.add_argument("--only", help="逗号分隔，同 install-hooks；默认全部")
    p.add_argument("--handoff", action="store_true", help="连 handoff 技能一起删")
    sub.add_parser("harnesses")
    p = sub.add_parser("hook"); p.add_argument("harness"); p.add_argument("event")
    sub.add_parser("sync")
    p = sub.add_parser("install-skill")
    p.add_argument("--to", help="逗号分隔的目标，或 all；默认 " + ",".join(DEFAULT_SKILL_TARGETS))
    p.add_argument("--dir", action="append", default=[], help="额外的技能目录（可重复），装到 <目录>/" + SKILL_NAME)
    p.add_argument("--list", action="store_true", help="列出可选目标")
    p = sub.add_parser("track-docs"); p.add_argument("mode", choices=["on", "off", "status"])
    sub.add_parser("version")
    # 0.1 版装的 hooks 用的旧命令；sync 之后就不再用，留着免得没升级的项目报错
    for c in ["hook-session-start", "hook-stop", "pre-commit"]:
        sub.add_parser(c)
    a = ap.parse_args(argv)
    root = Path(a.root).resolve() if a.root else default_root()
    if not root.is_dir():   # 写错路径时别顺手建出一个新目录来
        print(f"没有这个目录：{root}")
        return 2

    if a.cmd == "hook-session-start":
        a.cmd, a.harness, a.event = "hook", "claude", "session-start"
    elif a.cmd == "hook-stop":
        a.cmd, a.harness, a.event = "hook", "claude", "stop"
    elif a.cmd == "pre-commit":
        a.cmd, a.harness, a.event = "hook", "git", "pre-commit"

    if a.cmd == "init":
        return init(root, a.name or root.name)
    if a.cmd == "context":
        ctx = state_context(root, injected=False)
        print(ctx or f"{root} 没有 {STATE_REL}；先 init")
        return 0 if ctx else 1
    if a.cmd == "toc":
        return toc(root, a.path, a.depth)
    if a.cmd == "find":
        return find(root, a.query, a.path)
    if a.cmd == "show":
        return show(root, a.path, a.section)
    if a.cmd == "check":
        errors = check(root)
        if errors:
            print_errors(errors)
            return 1
        print(f"文档检查通过（{len(iter_md(root))} 份 Markdown）")
        return 0
    if a.cmd == "snapshot":
        return snapshot(root, a.m)
    if a.cmd == "log":
        r = dgit(root, "log", "--format=%h %ad %s", "--date=format:%Y-%m-%d %H:%M", "-30",
                 *(["--", a.path] if a.path else []))
        print(r.stdout or r.stderr or "（还没有快照）")
        return 0 if r.returncode == 0 else 1
    if a.cmd == "restore":
        return restore(root, a.path, a.rev)
    if a.cmd in ("install-hooks", "uninstall-hooks"):
        only = [s.strip() for s in a.only.split(",")] if a.only else None
        unknown = [s for s in only or [] if s not in HARNESSES]
        if unknown:
            print("不认识的 harness：" + ", ".join(unknown) + "；可选：" + ", ".join(HARNESSES))
            return 2
        if a.cmd == "uninstall-hooks":
            return uninstall_hooks(root, only, a.handoff)
        return 0 if install_hooks(root, only) else 1
    if a.cmd == "harnesses":
        for name, h in HARNESSES.items():
            print(f"{name:12} {h.summary}")
        return 0
    if a.cmd == "hook":
        h = HARNESSES.get(a.harness)
        if h is None:
            print(f"不认识的 harness：{a.harness}", file=sys.stderr)
            return 2
        payload = {}
        if h.reads_stdin and sys.stdin and not sys.stdin.isatty():
            # 按字节读：Windows 上 Antigravity 传来的 lastUserInput 等字段是 GBK，按文本读会整体解码失败、丢掉 payload
            raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode()
            try:
                payload = json.loads(raw.decode("utf-8", "replace") or "{}")
            except ValueError:
                payload = {}
        return h.handle(a.event, root, payload if isinstance(payload, dict) else {})
    if a.cmd == "sync":
        return sync(root)
    if a.cmd == "install-skill":
        if a.list:
            for name, (base, desc) in SKILL_TARGETS.items():
                mark = "*" if name in DEFAULT_SKILL_TARGETS else " "
                print(f"{mark} {name:12} {base:28} {desc}")
            print("* = 默认；其他 harness 用 --dir <它的技能目录>")
            return 0
        targets = None
        if a.to:
            targets = list(SKILL_TARGETS) if a.to.strip() == "all" else [s.strip() for s in a.to.split(",")]
            unknown = [t for t in targets if t not in SKILL_TARGETS]
            if unknown:
                print("不认识的目标：" + ", ".join(unknown) + "；可选：" + ", ".join(SKILL_TARGETS) + "，或用 --dir")
                return 2
        return install_skill(targets, a.dir)
    if a.cmd == "track-docs":
        return track_docs(root, a.mode)
    if a.cmd == "version":
        print(VERSION)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
