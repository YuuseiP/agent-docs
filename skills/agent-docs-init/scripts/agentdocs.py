"""agent-docs：给 agent 读的分级文档体系（AGENTS.md 路由 → 目录 INDEX → 文档章节）的工具。

只用标准库，Python 3.9+，单文件：会被原样复制到每个项目的 .agents/agentdocs/agentdocs.py。
本体放在技能包 agent-docs-init/ 里（SKILL.md + scripts/agentdocs.py + assets/project/ 模板），
这个技能包可以整体装进任何支持 Agent Skills（SKILL.md）的 harness。
文档（AGENTS.md / CLAUDE.md / GEMINI.md / docs/ / .agents/ / 各 harness 的配置）不进主 git 仓库，
由项目根目录下独立的本地仓库 .agentdocs.git 做版本快照，不推送到任何远端。

在项目里（用副本）：
  check                      校验：死链 / 未登记 / 行数上限 / 主仓库不得跟踪文档
  snapshot [-m 说明]          校验通过后把文档提交到 .agentdocs.git（无变化则跳过）
  log [路径]                  查看快照历史
  restore 路径 [版本]          从快照恢复（默认最近一次正常快照）；恢复前先把当前内容存一版
  install-hooks [--only a,b]  安装各 harness 的 hooks（默认装所有检测到的）
  harnesses                  列出支持的 harness
  hook <harness> <事件>        供 hooks 调用（stdin 是 harness 传来的 JSON）

只能用本体（技能包里的 scripts/agentdocs.py，旁边要有 assets/project/）：
  init [--name 项目名]        生成骨架 + 本地文档仓库 + hooks；已有文件不覆盖
  sync                       把本体复制到项目、重装 hooks、补 .gitignore（升级用，幂等）
  install-skill [--to a,b|all] [--dir 目录]
                             把整个技能包装到各 harness 的用户级技能目录（默认 claude,agents；--list 看全部）

-C 目录：指定项目根目录（默认：副本所在项目，或当前目录）。

新增 harness：写一个 Harness 子类并加 @register，见 README「新增 harness」。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

VERSION = "0.4.1"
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
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
SKIP_DIRS = {".git", ".agentdocs.git", "node_modules", ".venv", "venv", "worktrees"}
LIMITS = {"AGENTS.md": 80, "docs/state/STATE.md": 60}
INDEX_LIMIT = 40


def is_project_copy() -> bool:
    return HERE.parent.name == "agentdocs" and HERE.parent.parent.name == ".agents"


def default_root() -> Path:
    return HERE.parent.parent.parent if is_project_copy() else Path.cwd()


def run(args: list[str], cwd: Path, check: bool = False, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=check, env=env)


# git 执行 hook 时会设置 GIT_INDEX_FILE 等变量；文档仓库若继承它们，会把文档写进主仓库的索引（2026-11-19 的事故）
_HOOK_VARS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY",
              "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR"}


def dgit(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _HOOK_VARS}
    return run(["git", f"--git-dir={root / '.agentdocs.git'}", f"--work-tree={root}", *args], root, check, env)


def write_text(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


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

    def handle(self, event: str, root: Path, payload: dict) -> int:
        raise NotImplementedError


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


def hook_command(prefix: str, harness: str, event: str) -> str:
    return f'python "{prefix}{TOOL_REL}" hook {harness} {event}'


# ---------------------------------------------------------------- 核心动作（与 harness 无关）

def state_context(root: Path) -> str | None:
    state = root / "docs" / "state" / "STATE.md"
    if not state.exists():
        return None
    return ("（agent-docs 自动注入，无需再读这个文件）docs/state/STATE.md 当前内容：\n\n"
            + state.read_text(encoding="utf-8")
            + "\n\n规则入口在 AGENTS.md；文档不进主 git，收尾按 AGENTS.md §4 执行。")


def guard(root: Path, msg: str) -> list[str]:
    errors = check(root)
    if not errors:
        commit(root, msg)
    return errors


def rejected_staged(root: Path) -> list[str]:
    staged = run(["git", "diff", "--cached", "--name-only", "--diff-filter=d"], root).stdout.splitlines()
    return [s for s in staged if is_managed(s)]


# ---------------------------------------------------------------- Claude Code

@register
class ClaudeCode(Harness):
    name = "claude"
    summary = "Claude Code：SessionStart 注入 STATE.md；Stop 校验，不通过就拦下让它修，通过就快照"
    managed = [".claude/skills", ".claude/settings.json"]
    ignore = ["/.claude/"]
    EVENTS = {"SessionStart": ("session-start", None), "Stop": ("stop", "agent-docs 检查文档")}

    def install(self, root: Path) -> str:
        sp = root / ".claude" / "settings.json"
        settings = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
        hooks = settings.setdefault("hooks", {})
        for event, (sub, msg) in self.EVENTS.items():
            # 先去掉旧的 agent-docs 条目（升级时命令可能变了），别人的 hook 原样保留
            groups = []
            for g in hooks.get(event, []):
                kept = [h for h in g.get("hooks", []) if TOOL_REL not in h.get("command", "")]
                if kept:
                    groups.append({**g, "hooks": kept})
            h = {"type": "command", "shell": "bash",
                 "command": hook_command("$CLAUDE_PROJECT_DIR/", self.name, sub), "timeout": 60}
            if msg:
                h["statusMessage"] = msg
            groups.append({"hooks": [h]})
            hooks[event] = groups
        write_text(sp, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
        return ".claude/settings.json（SessionStart、Stop）"

    def handle(self, event: str, root: Path, payload: dict) -> int:
        # 输出一律 ASCII 转义：Windows 上 hook 的管道可能按 GBK 解码
        if event == "session-start":
            ctx = state_context(root)
            if ctx:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))
            return 0
        if event == "stop":
            if payload.get("stop_hook_active"):
                return 0  # 已经因本 hook 续跑过一次，不再拦，避免死循环
            errors = guard(root, f"auto: Claude Code 回合结束 {date.today().isoformat()}")
            if errors:
                reason = "agent-docs 文档检查未通过，按 AGENTS.md §4 修好再结束：\n" + "\n".join("- " + e for e in errors)
                print(json.dumps({"decision": "block", "reason": reason}))
            return 0
        print(f"claude：未知事件 {event}", file=sys.stderr)
        return 2


# ---------------------------------------------------------------- Antigravity

@register
class Antigravity(Harness):
    name = "antigravity"
    summary = "Antigravity：SessionStart 注入 STATE.md；Stop 校验，不通过就拦下让它修，通过就快照"
    # .agents/hooks.json 已在 CORE_MANAGED 的 .agents 与 CORE_IGNORE 的 /.agents/ 下
    EVENTS = {"SessionStart": "session-start", "Stop": "stop"}
    HOOK_NAME = "agent-docs"

    def install(self, root: Path) -> str:
        hp = root / ".agents" / "hooks.json"
        hooks = json.loads(hp.read_text(encoding="utf-8")) if hp.exists() else {}
        # Antigravity 的 hooks.json 顶层按 hook 名分块；只覆写 agent-docs 这一块，保留用户的其他 hook。
        # 执行时的工作目录是 hooks.json 所在目录（.agents/），因此相对路径从 ../ 回到项目根。
        hooks[self.HOOK_NAME] = {
            event: [{"type": "command", "command": hook_command("../", self.name, sub), "timeout": 60}]
            for event, sub in self.EVENTS.items()
        }
        write_text(hp, json.dumps(hooks, ensure_ascii=False, indent=2) + "\n")
        return ".agents/hooks.json（SessionStart、Stop）"

    def handle(self, event: str, root: Path, payload: dict) -> int:
        # 输出一律 ASCII 转义：Windows 上 hook 的管道可能按 GBK 解码
        if event == "session-start":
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
            if errors and not payload.get("continuationActive"):
                reason = "agent-docs 文档检查未通过，按 AGENTS.md §4 修好再结束：\n" + "\n".join("- " + e for e in errors)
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

    def install(self, root: Path) -> str:
        r = run(["git", "rev-parse", "--git-path", "hooks"], root)
        if r.returncode != 0:
            return "不是 git 仓库，跳过"
        hooks_dir = (root / r.stdout.strip()).resolve()
        if run(["git", "config", "core.hooksPath"], root).stdout.strip():
            return f"设置了 core.hooksPath（{hooks_dir}），未安装；请在那里的 pre-commit 里加一行：python {TOOL_REL} hook git pre-commit"
        pc = hooks_dir / "pre-commit"
        if pc.exists() and "agentdocs" not in pc.read_text(encoding="utf-8", errors="replace"):
            return f"已有别的 pre-commit，未覆盖；请手动在其中加一行：python {TOOL_REL} hook git pre-commit"
        write_text(pc, "#!/bin/sh\n# agent-docs：受管文档不进主仓库；顺便给文档做快照\n"
                        f'exec {hook_command("$(git rev-parse --show-toplevel)/", self.name, "pre-commit")}\n')
        pc.chmod(0o755)
        return ".git/hooks/pre-commit"

    def handle(self, event: str, root: Path, payload: dict) -> int:
        if event != "pre-commit":
            print(f"git：未知事件 {event}", file=sys.stderr)
            return 2
        bad = rejected_staged(root)
        if bad:
            print("agent-docs：受管文档不进主仓库，以下文件被拒绝提交：")
            for b in bad:
                print("  - " + b)
            print(f"处理：git restore --staged -- {' '.join(managed())}（文档版本由 .agentdocs.git 管）")
            return 1
        guard(root, "auto: 主仓库提交时快照")  # 文档有问题不拦主仓库的提交，只是不快照
        return 0


def install_hooks(root: Path, only: list[str] | None = None) -> None:
    for name, h in HARNESSES.items():
        if only is not None and name not in only:
            continue
        if only is None and not h.detect(root):
            print(f"[{name}] 未检测到，跳过")
            continue
        print(f"[{name}] {h.install(root)}")


# ================================================================ check

def iter_md(root: Path) -> list[Path]:
    found: set[Path] = set()
    for rel in managed():
        target = root / rel
        if target.is_file() and target.suffix == ".md":
            found.add(target)
        elif target.is_dir():
            for p in target.rglob("*.md"):
                if not any(part in SKIP_DIRS for part in p.relative_to(target).parts):
                    found.add(p)
    return sorted(found)


def strip_code(text: str) -> str:
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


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
        for target in LINK_RE.findall(strip_code(cur.read_text(encoding="utf-8"))):
            if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                continue
            path_str = target.split("#", 1)[0]
            if not path_str:
                continue
            resolved = (cur.parent / path_str).resolve()
            if resolved == area_resolved or area_resolved in resolved.parents:
                registered.add(resolved)
                if resolved.is_file() and resolved.suffix == ".md" and _is_sub_index(resolved) and resolved not in visited:
                    queue.append(resolved)
    return registered


def check(root: Path) -> list[str]:
    errors: list[str] = []
    for f in iter_md(root):
        for target in LINK_RE.findall(strip_code(f.read_text(encoding="utf-8"))):
            if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                continue
            path = target.split("#", 1)[0]
            if path and not (f.parent / path).exists():
                errors.append(f"死链：{f.relative_to(root).as_posix()} → {target}")

    agents_path = root / "AGENTS.md"
    agents = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""
    docs = root / "docs"
    for area in sorted(p for p in docs.iterdir() if p.is_dir()) if docs.exists() else []:
        index = area / "INDEX.md"
        if not index.exists():
            errors.append(f"缺 INDEX：docs/{area.name}/INDEX.md")
            continue
        if f"docs/{area.name}/" not in agents:
            errors.append(f"AGENTS.md 路由表未提到 docs/{area.name}/")
        index_text = index.read_text(encoding="utf-8")
        registered = _collect_registered(area, index)
        for md in sorted(area.rglob("*.md")):
            if md != index and md.resolve() not in registered:
                rel = md.relative_to(area).as_posix()
                errors.append(f"未登记：docs/{area.name}/{rel} 不在 docs/{area.name}/INDEX.md")
        n = len(index_text.splitlines())
        if n > INDEX_LIMIT:
            errors.append(f"超长：docs/{area.name}/INDEX.md {n} 行 > {INDEX_LIMIT}")

    for rel, limit in LIMITS.items():
        p = root / rel
        if not p.exists():
            errors.append(f"缺文件：{rel}")
        elif (n := len(p.read_text(encoding="utf-8").splitlines())) > limit:
            errors.append(f"超长：{rel} {n} 行 > {limit}")

    if (root / ".git").exists():
        tracked = run(["git", "ls-files", "--", *managed()], root).stdout.split()
        if tracked:
            errors.append("主仓库仍跟踪受管文档（文档不进主 git）：" + ", ".join(tracked[:5])
                          + ("…" if len(tracked) > 5 else "")
                          + f" → 在主仓库执行 git rm -r --cached -- {' '.join(managed())}")
    return errors


# ================================================================ snapshot / restore

def ensure_docrepo(root: Path) -> None:
    gd = root / ".agentdocs.git"
    if gd.exists():
        return
    run(["git", "init", "--bare", "-q", str(gd)], root, check=True)
    for k, v in [("core.bare", "false"), ("status.showUntrackedFiles", "no"), ("core.autocrlf", "false")]:
        run(["git", f"--git-dir={gd}", "config", k, v], root, check=True)
    (gd / "description").write_text("agent-docs 本地文档仓库：不推送到任何远端\n", encoding="utf-8")


def commit(root: Path, msg: str) -> str:
    """把受管路径提交到文档仓库；返回 commit 摘要，无变化返回空串。"""
    ensure_docrepo(root)
    tracked = set(dgit(root, "ls-files").stdout.splitlines())
    paths = [p for p in managed() if (root / p).exists() or any(t == p or t.startswith(p + "/") for t in tracked)]
    if not paths:
        return ""
    dgit(root, "add", "-f", "-A", "--", *paths, check=True)
    if dgit(root, "diff", "--cached", "--quiet").returncode == 0:
        return ""
    dgit(root, "commit", "-q", "--no-verify", "-m", msg, check=True)
    return dgit(root, "log", "-1", "--format=%h %s").stdout.strip()


def snapshot(root: Path, msg: str) -> int:
    errors = check(root)
    if errors:
        print_errors(errors)
        print("未快照：先修好上面的问题")
        return 1
    done = commit(root, msg)
    print(f"已快照：{done}" if done else "文档检查通过；与上次快照相比无变化")
    return 0


def restore(root: Path, path: str, rev: str | None) -> int:
    if rev is None:  # 默认：最近一次"正常"快照，跳过 restore 前自动保存的那些
        for line in dgit(root, "log", "--format=%H\t%s").stdout.splitlines():
            h, _, subj = line.partition("\t")
            if not subj.startswith("restore 前"):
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
    saved = commit(root, f"restore 前自动保存（将恢复 {path} 到 {sha[:7]}）")
    r = dgit(root, "checkout", sha, "--", path)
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
    gi = root / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    missing = [l for l in ignore_lines() if l not in text.splitlines()]
    if missing:
        block = ("\n" if text and not text.endswith("\n") else "") + \
                "\n# agent-docs：给 agent 读的文档不进主仓库（版本在 .agentdocs.git）\n" + "\n".join(missing) + "\n"
        write_text(gi, text + block)
        print(".gitignore：加入 " + " ".join(missing))


def copy_tool(root: Path) -> None:
    tool = root / TOOL_REL
    old = None
    if tool.exists():
        m = re.search(r'^VERSION = "([^"]+)"', tool.read_text(encoding="utf-8"), re.M)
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
    if not (root / ".git").exists():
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
    for src in sorted(TEMPLATES.rglob("*.tmpl")):
        rel = src.relative_to(TEMPLATES).as_posix()[:-len(".tmpl")]
        p = root / rel
        if p.exists():
            print(f"已存在，跳过：{rel}")
            continue
        write_text(p, render(src.read_text(encoding="utf-8"), name=name, today=today, tool=TOOL_REL))
        print(f"新建：{rel}")
    copy_tool(root)
    ensure_gitignore(root)
    untrack_managed(root)
    ensure_docrepo(root)
    install_hooks(root)
    return snapshot(root, f"init {today}")


def sync(root: Path) -> int:
    if not require_home("sync"):
        return 1
    if not (root / ".agentdocs.git").exists():
        print(f"{root} 还没有初始化（没有 .agentdocs.git）；用 init")
        return 1
    copy_tool(root)
    ensure_gitignore(root)
    untrack_managed(root)
    install_hooks(root)
    return snapshot(root, f"sync agent-docs {VERSION}")


def is_our_skill(d: Path) -> bool:
    sk = d / "SKILL.md"
    if not sk.exists():
        return d.is_dir() and not any(d.iterdir())
    head = sk.read_text(encoding="utf-8", errors="replace")[:500]
    return re.search(rf"^name:\s*{re.escape(SKILL_NAME)}\s*$", head, re.M) is not None


def is_link(p: Path) -> bool:
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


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
            m = re.search(r'^VERSION = "([^"]+)"', installed.read_text(encoding="utf-8"), re.M)
            if m and parse_version(m.group(1)) > parse_version(VERSION):
                return f"{dst}：已装的是更新的 {m.group(1)}，未覆盖"
        shutil.rmtree(target)
    shutil.copytree(SKILL_DIR, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    suffix = f" -> {target}" if target != dst else ""
    return f"{dst}{suffix}（{VERSION}）"


def install_skill(targets: list[str] | None, dirs: list[str]) -> int:
    if not require_home("install-skill"):
        return 1
    if targets is None:
        targets = [] if dirs else DEFAULT_SKILL_TARGETS
    for t in targets:
        base, _ = SKILL_TARGETS[t]
        print(f"[{t}] {copy_skill(Path(base).expanduser())}")
    for d in dirs:
        print(f"[dir] {copy_skill(Path(d).expanduser().resolve())}")
    print("新装的技能一般要新开会话才能被发现")
    return 0


# ================================================================ main

def print_errors(errors: list[str]) -> None:
    print(f"文档检查：{len(errors)} 个问题")
    for e in errors:
        print("  - " + e)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="agentdocs", description=f"agent-docs {VERSION}")
    ap.add_argument("-C", dest="root", help="项目根目录")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--name")
    sub.add_parser("check")
    p = sub.add_parser("snapshot"); p.add_argument("-m", default=f"snapshot {date.today().isoformat()}")
    p = sub.add_parser("log"); p.add_argument("path", nargs="?")
    p = sub.add_parser("restore"); p.add_argument("path"); p.add_argument("rev", nargs="?")
    p = sub.add_parser("install-hooks"); p.add_argument("--only", help="逗号分隔，如 claude,antigravity,git")
    sub.add_parser("harnesses")
    p = sub.add_parser("hook"); p.add_argument("harness"); p.add_argument("event")
    sub.add_parser("sync")
    p = sub.add_parser("install-skill")
    p.add_argument("--to", help="逗号分隔的目标，或 all；默认 " + ",".join(DEFAULT_SKILL_TARGETS))
    p.add_argument("--dir", action="append", default=[], help="额外的技能目录（可重复），装到 <目录>/" + SKILL_NAME)
    p.add_argument("--list", action="store_true", help="列出可选目标")
    sub.add_parser("version")
    # 0.1 版装的 hooks 用的旧命令；sync 之后就不再用，留着免得没升级的项目报错
    for c in ["hook-session-start", "hook-stop", "pre-commit"]:
        sub.add_parser(c)
    a = ap.parse_args(argv)
    root = Path(a.root).resolve() if a.root else default_root()

    if a.cmd == "hook-session-start":
        a.cmd, a.harness, a.event = "hook", "claude", "session-start"
    elif a.cmd == "hook-stop":
        a.cmd, a.harness, a.event = "hook", "claude", "stop"
    elif a.cmd == "pre-commit":
        a.cmd, a.harness, a.event = "hook", "git", "pre-commit"

    if a.cmd == "init":
        return init(root, a.name or root.name)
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
        return 0
    if a.cmd == "restore":
        return restore(root, a.path, a.rev)
    if a.cmd == "install-hooks":
        only = [s.strip() for s in a.only.split(",")] if a.only else None
        unknown = [s for s in only or [] if s not in HARNESSES]
        if unknown:
            print("不认识的 harness：" + ", ".join(unknown) + "；可选：" + ", ".join(HARNESSES))
            return 2
        install_hooks(root, only)
        return 0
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
            try:
                payload = json.loads(sys.stdin.read() or "{}")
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
    if a.cmd == "version":
        print(VERSION)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
