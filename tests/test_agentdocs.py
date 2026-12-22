"""端到端测试：在临时 git 仓库里跑真实的 init / hooks / commit。

运行：python -m unittest discover -s tests -v
每个场景都对应一个真实踩过或必须守住的约束，新增 harness 时照着加一组。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
SKILL = HOME / "skills" / "agent-docs-init"
TOOL = SKILL / "scripts" / "agentdocs.py"
SHIM = HOME / "agentdocs.py"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "PYTHONUTF8": "1",
       # 不读真实的 ~/.codex/config.toml（Codex 适配器只读它判断有没有信任记录）
       "CODEX_HOME": str(Path(tempfile.gettempdir()) / "agentdocs-test-no-codex-home")}


def sh(args, cwd, input=None, check=True):
    r = subprocess.run(args, cwd=cwd, input=input, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV)
    if check and r.returncode != 0:
        raise AssertionError(f"{args} 失败（{r.returncode}）：\n{r.stdout}\n{r.stderr}")
    return r


def rmtree(path):
    """git 的对象文件是只读的，Windows 上 shutil.rmtree 直接删会失败，临时目录就一直留着。"""
    for d, _, files in os.walk(path):
        for name in files:
            p = os.path.join(d, name)
            if not os.path.islink(p):
                os.chmod(p, 0o600)
    shutil.rmtree(path)


class ProjectCase(unittest.TestCase):
    """一个刚 init 好的临时项目。DIRNAME 改成带中文和空格的，就顺带覆盖这类路径。"""
    DIRNAME = "demo"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentdocs-test-"))
        self.addCleanup(rmtree, self.tmp)
        self.root = self.tmp / self.DIRNAME
        self.root.mkdir()
        sh(["git", "init", "-q"], self.root)
        (self.root / "app.py").write_text("print(1)\n", encoding="utf-8")
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "init"], self.root)
        sh([sys.executable, str(TOOL), "-C", str(self.root), "init", "--name", "demo"], self.root)
        self.copy = self.root / ".agents" / "agentdocs" / "agentdocs.py"

    def tool(self, *args, input=None, check=True):
        return sh([sys.executable, str(self.copy), *args], self.root, input=input, check=check)

    def doc_log(self):
        return self.tool("log").stdout

    def main_tracked(self):
        return sh(["git", "ls-files"], self.root).stdout.split()

    def break_docs(self):
        with open(self.root / "AGENTS.md", "a", encoding="utf-8") as f:
            f.write("\n[坏链](docs/nope.md)\n")

    def sync(self):
        return sh([sys.executable, str(TOOL), "-C", str(self.root), "sync"], self.root)


class Project(ProjectCase):
    # ---------------------------------------------------------------- init
    def test_init(self):
        self.assertTrue(self.copy.exists())
        self.assertIn("init", self.doc_log())
        gi = (self.root / ".gitignore").read_text(encoding="utf-8")
        for line in ["/AGENTS.md", "/docs/", "/.claude/", "/.agentdocs.git/"]:
            self.assertIn(line, gi)
        self.assertEqual(self.tool("check").returncode, 0)
        settings = json.loads((self.root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(settings["hooks"]), {"SessionStart", "PreToolUse", "Stop"})
        self.assertEqual(settings["hooks"]["PreToolUse"][0]["matcher"], "Read")
        agy_hooks = json.loads((self.root / ".agents" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("agent-docs", agy_hooks)
        self.assertEqual(set(agy_hooks["agent-docs"]), {"SessionStart", "PreToolUse", "Stop"})
        pre = agy_hooks["agent-docs"]["PreToolUse"][0]
        self.assertEqual(pre["matcher"], "read_file|view_file")
        self.assertIn("hook antigravity pre-read", pre["hooks"][0]["command"])
        self.assertIn("hook antigravity session-start", agy_hooks["agent-docs"]["SessionStart"][0]["command"])
        self.assertIn("hook antigravity stop", agy_hooks["agent-docs"]["Stop"][0]["command"])
        self.assertIn("hook git pre-commit", (self.root / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8"))
        self.assertIn("交付前必测", (self.root / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("AGENTS.md §3", (self.root / ".agents" / "skills" / "handoff" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("decisions.md", (self.root / "docs" / "state" / "INDEX.md").read_text(encoding="utf-8"))
        self.assertIn("agentdocs.py context", (self.root / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("agentdocs.py toc", (self.root / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("目标与总体规划", (self.root / "docs" / "state" / "STATE.md").read_text(encoding="utf-8"))

    def test_init_from_copy_refused(self):
        r = self.tool("init", check=False)
        self.assertNotEqual(r.returncode, 0)

    # ---------------------------------------------------------------- git pre-commit
    def test_precommit_rejects_docs(self):
        sh(["git", "add", "-f", "AGENTS.md"], self.root)
        r = sh(["git", "commit", "-qm", "x"], self.root, check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("AGENTS.md", r.stdout + r.stderr)

    def test_precommit_snapshot_keeps_main_index_clean(self):
        """回归：pre-commit 里继承了 GIT_INDEX_FILE，文档被写进主仓库索引（2026-11-19）。"""
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("x\n")
        (self.root / "app.py").write_text("print(2)\n", encoding="utf-8")
        sh(["git", "add", "app.py", ".gitignore"], self.root)
        sh(["git", "commit", "-qm", "change"], self.root)
        self.assertEqual(sorted(self.main_tracked()), [".gitignore", "app.py"])
        self.assertEqual(sh(["git", "status", "--porcelain"], self.root).stdout.strip(), "")
        self.assertIn("主仓库提交时快照", self.doc_log())

    def test_precommit_broken_docs_does_not_block_main(self):
        self.break_docs()
        (self.root / "app.py").write_text("print(3)\n", encoding="utf-8")
        sh(["git", "add", "app.py"], self.root)
        sh(["git", "commit", "-qm", "change"], self.root)
        self.assertNotIn("主仓库提交时快照", self.doc_log())

    # ---------------------------------------------------------------- track-docs（私有仓库：文档随主仓库提交）
    def test_track_docs_on_commits_docs(self):
        self.tool("track-docs", "on")
        self.assertIn("on", self.tool("track-docs", "status").stdout)
        gi = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        for line in ["/AGENTS.md", "/docs/", "/.claude/", "/.agents/"]:
            self.assertNotIn(line, gi)
        for line in ["/.agentdocs.git/", "/.claude/settings.local.json", "/.claude/worktrees/"]:
            self.assertIn(line, gi)
        agents = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("文档随私有仓库提交", agents)
        self.assertIn("转公开前必须先停下审查", agents)
        self.assertNotIn("文档不进主 git 仓库", agents)
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "docs in"], self.root)
        tracked = self.main_tracked()
        for f in ["AGENTS.md", "docs/state/STATE.md", ".agents/agentdocs/agentdocs.py",
                  ".agents/agentdocs/track-docs", ".claude/settings.json"]:
            self.assertIn(f, tracked)
        self.assertFalse(any(t.startswith(".agentdocs.git") for t in tracked))
        self.assertEqual(self.tool("check").returncode, 0)
        self.assertIn("主仓库提交时快照", self.doc_log())

    def test_track_docs_on_still_rejects_private_files(self):
        self.tool("track-docs", "on")
        (self.root / ".claude" / "settings.local.json").write_text("{}\n", encoding="utf-8")
        sh(["git", "add", "-f", ".claude/settings.local.json"], self.root)
        r = sh(["git", "commit", "-qm", "x"], self.root, check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("settings.local.json", r.stdout + r.stderr)

    def test_track_docs_sync_keeps_mode(self):
        self.tool("track-docs", "on")
        sh([sys.executable, str(TOOL), "-C", str(self.root), "sync"], self.root)
        gi = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertNotIn("/AGENTS.md", gi)
        self.assertIn("文档随私有仓库提交", (self.root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_track_docs_off_restores_default(self):
        self.tool("track-docs", "on")
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "docs in"], self.root)
        out = self.tool("track-docs", "off").stdout
        self.assertIn("历史提交里仍有", out)
        self.assertFalse((self.root / ".agents" / "agentdocs" / "track-docs").exists())
        gi = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        for line in ["/AGENTS.md", "/docs/", "/.claude/", "/.agentdocs.git/"]:
            self.assertIn(line, gi)
        self.assertNotIn("# agent-docs：track-docs on，文档随私有仓库提交；以下仍不提交", gi)
        self.assertIn("文档不进主 git 仓库", (self.root / "AGENTS.md").read_text(encoding="utf-8"))
        sh(["git", "commit", "-qm", "docs out"], self.root)
        self.assertFalse(any(t.startswith(("AGENTS.md", "docs/", ".agents/", ".claude/")) for t in self.main_tracked()))
        self.assertEqual(self.tool("check").returncode, 0)

    def track_and_clone(self):
        """开 track-docs、提交、克隆一份（像云端会话拿到的那样）。"""
        self.tool("track-docs", "on")
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "docs in"], self.root)
        clone = self.tmp / "clone"
        sh(["git", "clone", "-q", str(self.root), str(clone)], self.tmp)
        return clone

    def test_track_docs_round_trip_restores_files(self):
        files = [self.root / ".gitignore", self.root / "AGENTS.md"]
        before = [p.read_bytes() for p in files]
        for _ in range(2):   # 重复执行结果一样
            self.tool("track-docs", "on")
        once = [p.read_bytes() for p in files]
        self.tool("track-docs", "on")
        self.assertEqual([p.read_bytes() for p in files], once)
        out = self.tool("track-docs", "off").stdout
        self.assertEqual([p.read_bytes() for p in files], before)
        self.assertNotIn("历史提交里仍有", out)       # 文档从没提交过，就不用吓人
        self.assertIn("本来就是 off", self.tool("track-docs", "off").stdout)
        self.assertEqual([p.read_bytes() for p in files], before)

    def test_track_docs_keeps_machine_specific_codex_hooks_local(self):
        """.codex/hooks.json 里是本机绝对路径：不提交；但旧版已经提交过的也不拦。"""
        self.tool("install-hooks", "--only", "codex")
        self.assertIn(self.root.as_posix(), (self.root / ".codex" / "hooks.json").read_text(encoding="utf-8"))
        self.tool("track-docs", "on")
        sh(["git", "add", "-A"], self.root)
        self.assertNotIn(".codex/hooks.json", self.main_tracked())
        sh(["git", "add", "-f", ".codex/hooks.json"], self.root)
        sh(["git", "commit", "-qm", "docs in"], self.root)
        self.assertEqual(self.tool("check").returncode, 0)

    def test_track_docs_reports_files_that_stay_ignored(self):
        with open(self.root / ".gitignore", "a", encoding="utf-8") as f:
            f.write("CLAUDE.md\n!GEMINI.md\n")
        out = self.tool("track-docs", "on").stdout
        self.assertRegex(out, r"CLAUDE\.md（\.gitignore:\d+ 的 CLAUDE\.md）")
        self.assertNotIn("GEMINI.md（", out)
        self.assertNotIn("AGENTS.md（", out)

    def test_track_docs_rewritten_rule_line_is_not_lost(self):
        p = self.root / "AGENTS.md"
        text = p.read_text(encoding="utf-8")
        p.write_text(text.replace("- **文档不进主 git 仓库**", "- **文档不进主 git 仓库**（截图除外）"), encoding="utf-8")
        out = self.tool("track-docs", "on").stdout
        self.assertIn("（截图除外）", out)                       # 打印出原文
        self.assertIn("track-docs on 前自动保存", self.doc_log())  # 也存了快照

    def test_track_docs_refuses_uninitialised_dir(self):
        d = self.tmp / "empty"
        d.mkdir()
        r = sh([sys.executable, str(TOOL), "-C", str(d), "track-docs", "on"], d, check=False)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(list(d.iterdir()), [])

    def test_tracked_docs_do_not_count_as_code(self):
        self.tool("track-docs", "on")
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "docs in"], self.root)
        self.claude("session-start", session_id="d1")
        with open(self.root / "AGENTS.md", "a", encoding="utf-8") as f:
            f.write("<!-- x -->\n")
        self.assertIsNone(self.claude("stop", session_id="d1"))
        sh(["git", "commit", "-qam", "docs only"], self.root)
        self.assertIsNone(self.claude("stop", session_id="d1"))
        (self.root / "app.py").write_text("print(9)\n", encoding="utf-8")
        self.assertEqual(self.claude("stop", session_id="d1")["decision"], "block")

    def test_tracked_clone_works_and_knows_state_is_stale(self):
        """云端克隆：没有 .agentdocs.git，文件的 mtime 全是现在。"""
        clone = self.track_and_clone()
        copy = str(clone / ".agents" / "agentdocs" / "agentdocs.py")
        run_in = lambda *a, input="{}": sh([sys.executable, copy, *a], clone, input=input).stdout
        self.assertNotIn("可能过时", run_in("context"))
        start = json.dumps({"session_id": "c1"})
        self.assertIn("additionalContext", run_in("hook", "claude", "session-start", input=start))
        (clone / "app.py").write_text("print(3)\n", encoding="utf-8")
        self.assertIn("只提醒一次", json.loads(run_in("hook", "claude", "stop", input=start))["reason"])   # 收尾提醒也管用
        out = sh([sys.executable, str(TOOL), "-C", str(clone), "sync"], clone).stdout                      # 不用重新 init
        self.assertIn("[git] .git/hooks/pre-commit", out)
        later = {**ENV, "GIT_COMMITTER_DATE": "2037-01-01T00:00:00"}
        subprocess.run(["git", "commit", "-qam", "会话外的提交"], cwd=clone, env=later, check=True, capture_output=True)
        again = self.tmp / "again"
        sh(["git", "clone", "-q", str(clone), str(again)], self.tmp)
        for p in again.rglob("*.md"):
            os.utime(p, (2200000000, 2200000000))     # 克隆发生在那次提交之后
        out = sh([sys.executable, str(again / ".agents/agentdocs/agentdocs.py"), "context"], again).stdout
        self.assertIn("可能过时", out)

    # ---------------------------------------------------------------- Claude Code
    def test_claude_session_start(self):
        out = self.tool("hook", "claude", "session-start", input="{}").stdout
        out.encode("ascii")  # 必须是纯 ASCII（Windows 管道可能按 GBK 解码）
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("项目当前状态", ctx)

    def test_claude_stop_blocks_then_releases(self):
        self.break_docs()
        out = self.tool("hook", "claude", "stop", input="{}").stdout
        out.encode("ascii")
        self.assertEqual(json.loads(out)["decision"], "block")
        self.assertEqual(self.tool("hook", "claude", "stop", input='{"stop_hook_active": true}').stdout, "")

    def test_claude_stop_snapshots(self):
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("y\n")
        self.assertEqual(self.tool("hook", "claude", "stop", input="{}").stdout, "")
        self.assertIn("Claude Code 回合结束", self.doc_log())

    def test_claude_stop_hook_active_still_snapshots(self):
        """续跑那一回合不再拦，但修好的文档仍要快照（0.4 会直接跳过）。"""
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("fixed\n")
        self.assertEqual(self.tool("hook", "claude", "stop", input='{"stop_hook_active": true}').stdout, "")
        self.assertIn("Claude Code 回合结束", self.doc_log())

    def claude(self, event, **payload):
        out = self.tool("hook", "claude", event, input=json.dumps(payload)).stdout
        out.encode("ascii")
        return json.loads(out) if out.strip() else None

    def test_claude_nudges_once_when_code_changed_but_state_untouched(self):
        self.claude("session-start", session_id="s1")
        self.assertIsNone(self.claude("stop", session_id="s1"))           # 什么都没改：不提醒
        (self.root / "app.py").write_text("print(42)\n", encoding="utf-8")
        out = self.claude("stop", session_id="s1")
        self.assertEqual(out["decision"], "block")
        self.assertIn("只提醒一次", out["reason"])
        self.assertIsNone(self.claude("stop", session_id="s1"))           # 同一会话不再提醒
        self.assertIsNone(self.claude("stop", session_id="unknown"))      # 没有 session-start 基线：不提醒

    def test_claude_no_nudge_when_state_updated(self):
        self.claude("session-start", session_id="s2")
        (self.root / "app.py").write_text("print(43)\n", encoding="utf-8")
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("- 做完了 43\n")
        self.assertIsNone(self.claude("stop", session_id="s2"))

    def test_claude_resume_keeps_session_baseline(self):
        self.claude("session-start", session_id="s3")
        (self.root / "app.py").write_text("print(44)\n", encoding="utf-8")
        self.claude("session-start", session_id="s3", source="compact")   # 压缩后重新注入，基线不重置
        self.assertEqual(self.claude("stop", session_id="s3")["decision"], "block")

    # ---------------------------------------------------------------- 开工上下文（context / SessionStart）
    def test_context_has_git_facts(self):
        ctx = self.claude("session-start")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("实时 git 信息", ctx)
        self.assertIn("init", ctx)                  # 最近提交
        self.assertNotIn("可能过时", ctx)           # init 刚写的 STATE 不算过时（含 .gitignore 的宽限）
        out = self.tool("context").stdout
        self.assertIn("项目当前状态", out)
        self.assertNotIn("（agent-docs 自动注入", out)

    def test_context_flags_stale_state(self):
        state = self.root / "docs" / "state" / "STATE.md"
        old = state.stat().st_mtime - 3600
        os.utime(state, (old, old))
        (self.root / "app.py").write_text("print(5)\n", encoding="utf-8")
        sh(["git", "add", "app.py"], self.root)
        sh(["git", "commit", "-qm", "会话外的提交"], self.root)
        out = self.tool("context").stdout
        self.assertIn("可能过时", out)
        self.assertIn("* ", out)
        self.assertIn("会话外的提交", out)

    def test_context_keeps_global_view(self):
        """按需读细节的前提：全局规划和最近决策常驻在开工上下文里，decisions 只带最近几条。"""
        dec = self.root / "docs" / "state" / "decisions.md"
        with open(dec, "a", encoding="utf-8") as f:
            for i in range(12):
                f.write(f"| 2026-11-{i + 1:02d} | 决策{i} | 用户 |\n")
        out = self.tool("context").stdout
        self.assertIn("目标与总体规划", out)
        self.assertIn("决策11", out)
        self.assertNotIn("决策6 ", out)
        self.assertNotIn("| 日期 |", out)
        self.assertIn("对照上面的「目标与总体规划」", out)

    # ---------------------------------------------------------------- 按需阅读（toc / find / show）
    def big_doc(self):
        d = self.root / "docs" / "design"
        d.mkdir()
        lines = ["# 战斗设计", "", "> 管战斗数值；上级：[INDEX.md](INDEX.md)", ""]
        for i in range(1, 4):
            lines += [f"## {i}. 模块{i}", ""]
            for j in range(1, 3):
                lines += [f"### {i}.{j} 子节{i}{j}", ""] + [f"模块{i}.{j} 第{k}行" for k in range(50)] + [""]
        lines[200] += " 暴击倍率 1.5"
        lines += ["```", "## 代码块里的不是标题", "```"]
        (d / "combat.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (d / "INDEX.md").write_text("# design\n\n| 文件 | 何时读 |\n|---|---|\n| [combat.md](combat.md) | 改战斗 §2 |\n", encoding="utf-8")
        return "docs/design/combat.md", lines

    def test_toc_lists_sections_with_lines(self):
        rel, lines = self.big_doc()
        out = self.tool("toc", rel).stdout
        self.assertIn(f"L1-{len(lines)}  # 战斗设计", out)
        self.assertRegex(out, r"L5-\d+  ## 1\. 模块1")
        self.assertIn("### 2.1 子节21", out)
        self.assertNotIn("代码块里的不是标题", out)
        self.assertIn("管战斗数值", out)                      # 导语
        self.assertNotIn("### ", self.tool("toc", rel, "--depth", "2").stdout)
        self.assertIn("docs/design/combat.md（", self.tool("toc").stdout)   # 文档地图

    def test_show_one_section_with_context(self):
        rel, lines = self.big_doc()
        out = self.tool("show", rel, "2.1").stdout
        self.assertIn("战斗设计 > 2. 模块2 > 2.1 子节21", out)   # 面包屑
        self.assertIn("同级：▶2.1 子节21", out)                 # 同级节
        self.assertIn("管战斗数值", out)                         # 导语
        self.assertIn("模块2.1 第49行", out)
        self.assertNotIn("模块2.2 第0行", out)                   # 只打印这一节
        self.assertNotIn("模块1.1 第0行", out)
        self.assertIn("子节32", self.tool("show", rel, "子节32").stdout)
        self.assertIn("    6  ", self.tool("show", rel, "L6-8").stdout)
        whole = self.tool("show", rel).stdout                   # 大文档不整份打印，改给目录
        self.assertIn("不整份打印", whole)
        self.assertNotIn("模块1.1 第0行", whole)

    def test_claude_pre_read_denies_whole_big_doc_with_toc(self):
        rel, lines = self.big_doc()
        full = str(self.root / rel)
        out = self.claude("pre-read", session_id="s1", tool_name="Read", tool_input={"file_path": full})
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("### 2.1 子节21", hso["permissionDecisionReason"])        # 直接给目录，省一轮
        self.assertIn("目标与总体规划", hso["permissionDecisionReason"])
        self.assertIn("第二次会放行", hso["permissionDecisionReason"])
        # 正确性优先：同一会话坚持整份读时第二次放行；别的会话照样先拦一次；没有会话 id 时不拦
        self.assertIsNone(self.claude("pre-read", session_id="s1", tool_input={"file_path": full}))
        self.assertIsNotNone(self.claude("pre-read", session_id="s2", tool_input={"file_path": full}))
        self.assertIsNone(self.claude("pre-read", tool_input={"file_path": full}))
        # 按需读、短文档、非受管文件（代码）、不存在的路径：都放行
        s3 = {"session_id": "s3"}
        self.assertIsNone(self.claude("pre-read", **s3, tool_input={"file_path": full, "offset": 100, "limit": 50}))
        self.assertIsNone(self.claude("pre-read", **s3, tool_input={"file_path": str(self.root / "docs/state/STATE.md")}))
        (self.root / "big.py").write_text("x = 1\n" * 500, encoding="utf-8")
        self.assertIsNone(self.claude("pre-read", **s3, tool_input={"file_path": str(self.root / "big.py")}))
        self.assertIsNone(self.claude("pre-read", **s3, tool_input={"file_path": str(self.root / "nope.md")}))
        self.assertIsNone(self.claude("pre-read", **s3, tool_input={}))
        # 拦截记录不影响同一会话的收尾提醒
        self.claude("session-start", session_id="s4")
        self.claude("pre-read", session_id="s4", tool_input={"file_path": full})
        (self.root / "app.py").write_text("print(42)\n", encoding="utf-8")
        self.assertEqual(self.claude("stop", session_id="s4")["decision"], "block")

    def test_find_groups_hits_by_section(self):
        rel, lines = self.big_doc()
        out = self.tool("find", "暴击").stdout
        self.assertIn(rel, out)
        self.assertRegex(out, r"L\d+-\d+  战斗设计 > 2\. 模块2 > 2\.2 子节22  · 1 处：L201")
        self.assertNotEqual(self.tool("find", "完全不存在的词", check=False).returncode, 0)

    # ---------------------------------------------------------------- Antigravity
    def test_antigravity_session_start(self):
        out = self.tool("hook", "antigravity", "session-start", input="{}").stdout
        out.encode("ascii")  # 必须是纯 ASCII（Windows 管道可能按 GBK 解码）
        steps = json.loads(out)["injectSteps"]
        self.assertEqual(len(steps), 1)
        ctx = steps[0]["systemMessage"]["systemMessage"]
        self.assertIn("项目当前状态", ctx)
        # 没有 STATE.md 时也返回合法 JSON
        (self.root / "docs" / "state" / "STATE.md").unlink()
        empty = self.tool("hook", "antigravity", "session-start", input="{}").stdout
        self.assertEqual(json.loads(empty), {})

    def test_antigravity_stop_blocks_then_releases(self):
        self.break_docs()
        out = self.tool("hook", "antigravity", "stop",
                        input=json.dumps({"terminationReason": "NO_TOOL_CALL", "fullyIdle": True})).stdout
        out.encode("ascii")
        data = json.loads(out)
        self.assertEqual(data["decision"], "continue")
        self.assertIn("docs/nope.md", data["reason"])
        # continuationActive=True 时不再拦，防死循环
        rel = json.loads(self.tool("hook", "antigravity", "stop",
                                   input=json.dumps({"continuationActive": True, "terminationReason": "NO_TOOL_CALL"})).stdout)
        self.assertNotEqual(rel["decision"], "continue")
        # 用户取消或后台任务未结束时不拦
        for payload in [{"terminationReason": "USER_CANCELED"},
                        {"terminationReason": "ERROR"},
                        {"terminationReason": "NO_TOOL_CALL", "fullyIdle": False}]:
            res = json.loads(self.tool("hook", "antigravity", "stop", input=json.dumps(payload)).stdout)
            self.assertNotEqual(res["decision"], "continue", payload)

    def test_antigravity_stop_snapshots(self):
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("z\n")
        res = json.loads(self.tool("hook", "antigravity", "stop",
                                   input=json.dumps({"terminationReason": "NO_TOOL_CALL", "fullyIdle": True})).stdout)
        self.assertNotEqual(res["decision"], "continue")
        self.assertIn("Antigravity 回合结束", self.doc_log())
        # 续跑修好文档后仍自动快照
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("fixed\n")
        res2 = json.loads(self.tool("hook", "antigravity", "stop",
                                    input=json.dumps({"continuationActive": True, "terminationReason": "NO_TOOL_CALL"})).stdout)
        self.assertNotEqual(res2["decision"], "continue")
        self.assertEqual(self.doc_log().count("Antigravity 回合结束"), 2)

    def agy_raw(self, event, payload: dict) -> dict:
        """按 Antigravity 在 Windows 上的真实样子送 payload：JSON 结构 ASCII，lastUserInput 是 GBK 字节。"""
        raw = json.dumps(payload).encode("ascii").replace(b"@GBK@", "继续上次的工作".encode("gbk"))
        r = subprocess.run([sys.executable, str(self.copy), "hook", "antigravity", event], cwd=self.root,
                           input=raw, capture_output=True, env=ENV)
        return json.loads(r.stdout.decode("ascii"))

    def test_antigravity_nudges_once_with_gbk_payload(self):
        base = {"conversationId": "c1", "lastUserInput": "@GBK@", "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True, "continuationActive": False}
        self.agy_raw("session-start", base)
        (self.root / "app.py").write_text("print(7)\n", encoding="utf-8")
        first = self.agy_raw("stop", base)
        self.assertEqual(first["decision"], "continue")   # 只有读到了 conversationId 才可能提醒
        self.assertIn("只提醒一次", first["reason"])
        self.assertEqual(self.agy_raw("stop", base)["decision"], "allow")

    def test_antigravity_stop_loop_guard_uses_execution_num(self):
        """实测：Antigravity 续跑时 continuationActive 仍是 False，只有 executionNum 在涨。"""
        self.break_docs()
        base = {"conversationId": "c9", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "continuationActive": False}
        self.agy_raw("session-start", base)
        self.assertEqual(self.agy_raw("stop", {**base, "executionNum": 0})["decision"], "continue")
        self.assertEqual(self.agy_raw("stop", {**base, "executionNum": 1})["decision"], "allow")   # 续跑：不再拦
        self.assertEqual(self.agy_raw("stop", {**base, "executionNum": 2})["decision"], "continue")  # 新一轮：照拦
        # 没有会话 id：executionNum > 0 一律放行，宁可少拦不死循环
        self.assertEqual(self.agy_raw("stop", {"terminationReason": "NO_TOOL_CALL", "executionNum": 3})["decision"], "allow")

    def test_antigravity_pre_read_denies_whole_big_doc_once(self):
        rel, lines = self.big_doc()
        full = str(self.root / rel)
        call = lambda args, sid="c1": self.agy_raw("pre-read", {"conversationId": sid, "toolCall": {"name": "read_file", "args": args}})
        first = call({"Path": full})
        self.assertEqual(first["decision"], "deny")
        self.assertIn("### 2.1 子节21", first["reason"])
        self.assertIn("StartLine", first["reason"])          # 用 Antigravity 自己的工具说法
        self.assertNotIn("offset", first["reason"])
        self.assertEqual(call({"Path": full})["decision"], "allow")                        # 坚持整份：放行
        self.assertEqual(call({"Path": full, "StartLine": 5, "EndLine": 40}, "c2")["decision"], "allow")
        self.assertEqual(call({"AbsolutePath": full}, "c3")["decision"], "deny")          # view_file 的参数名
        self.assertEqual(call({"Path": str(self.root / "docs/state/STATE.md")}, "c4")["decision"], "allow")
        self.assertEqual(self.agy_raw("pre-read", {})["decision"], "allow")

    def test_antigravity_command_runs_from_agents_dir(self):
        """Antigravity 执行 hook 时 cwd 是 hooks.json 所在目录（.agents/），验证生成的命令可直接运行。"""
        hooks = json.loads((self.root / ".agents" / "hooks.json").read_text(encoding="utf-8"))
        cmd = hooks["agent-docs"]["SessionStart"][0]["command"]
        r = subprocess.run(cmd, cwd=self.root / ".agents", input="{}", shell=True,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV)
        self.assertEqual(r.returncode, 0, f"{cmd} 失败：\n{r.stdout}\n{r.stderr}")
        ctx = json.loads(r.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("项目当前状态", ctx)

    # ---------------------------------------------------------------- Codex
    def codex(self, event, **payload):
        out = self.tool("hook", "codex", event, input=json.dumps(payload)).stdout
        out.encode("ascii")
        return json.loads(out) if out.strip() else None

    def test_codex_install_merges_and_is_idempotent(self):
        hp = self.root / ".codex" / "hooks.json"
        hp.parent.mkdir(exist_ok=True)
        hp.write_text(json.dumps({"description": "mine", "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "rtk hook codex"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}), encoding="utf-8")
        out = self.tool("install-hooks", "--only", "codex").stdout
        self.assertIn("/hooks", out)                                       # 提醒去 Codex 里信任
        self.tool("install-hooks", "--only", "codex")                      # 幂等
        data = json.loads(hp.read_text(encoding="utf-8"))
        self.assertEqual(data["description"], "mine")
        h = data["hooks"]
        self.assertEqual(set(h), {"SessionStart", "PreToolUse", "Stop"})
        # 用户的条目留在原位（Codex 按位置 + 哈希记信任），我们的追加在后面且只有一份
        self.assertEqual(h["PreToolUse"][0]["hooks"][0]["command"], "rtk hook codex")
        self.assertEqual(h["Stop"][0]["hooks"][0]["command"], "echo mine")
        self.assertEqual([len(h[e]) for e in ("SessionStart", "PreToolUse", "Stop")], [1, 2, 2])
        self.assertEqual(h["PreToolUse"][1]["matcher"], "^Bash$")
        ss = h["SessionStart"][0]
        self.assertEqual(ss["matcher"], "startup|resume|clear|compact")
        self.assertEqual(ss["hooks"][0]["additionalContextLimit"], 0)     # 正确性优先：注入全文
        cmd = h["Stop"][1]["hooks"][0]["command"]
        self.assertIn(self.root.resolve().as_posix() + "/.agents/agentdocs/agentdocs.py", cmd)   # 绝对路径
        self.assertTrue(cmd.endswith("hook codex stop"))
        # 从子目录（Codex 的会话 cwd）直接跑这条命令也能注入
        sub = self.root / "src"; sub.mkdir()
        r = subprocess.run(ss["hooks"][0]["command"], cwd=sub, input="{}", shell=True, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=ENV)
        self.assertIn("项目当前状态", json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"])
        # 有信任记录时不再提醒
        home = self.root / "codexhome"; home.mkdir()
        keys = [f"[hooks.state.'{hp.resolve()}:{k}:{i}:0']" for k, i in
                (("session_start", 0), ("pre_tool_use", 1), ("stop", 1))]
        toml = "".join(k + '\ntrusted_hash = "sha256:x"\n' for k in keys)
        (home / "config.toml").write_text(toml, encoding="utf-8")
        r = subprocess.run([sys.executable, str(self.copy), "install-hooks", "--only", "codex"], cwd=self.root,
                           capture_output=True, text=True, encoding="utf-8", env={**ENV, "CODEX_HOME": str(home)})
        self.assertIn("已有信任记录", r.stdout)

    def test_codex_session_start_and_stop(self):
        out = self.codex("session-start", session_id="x1", source="startup")
        self.assertIn("项目当前状态", out["hookSpecificOutput"]["additionalContext"])
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("y\n")
        self.assertIsNone(self.codex("stop", session_id="x1", stop_hook_active=False))
        self.assertIn("Codex 回合结束", self.doc_log())
        self.break_docs()
        out = self.codex("stop", session_id="x1", stop_hook_active=False)
        self.assertEqual(out["decision"], "block")
        self.assertIn("docs/nope.md", out["reason"])
        self.assertIsNone(self.codex("stop", session_id="x1", stop_hook_active=True))   # 续跑：不再拦

    def test_codex_pre_read_parses_shell_commands(self):
        rel, lines = self.big_doc()
        full = str(self.root / rel)
        deny = [f"Get-Content {rel}", f'Get-Content -Raw -Path "{rel}"', f"cat {rel}", f"cat -n {rel}",
                f"Get-Content '{full}' -Encoding utf8", f"git status; gc {rel}", f"cat {rel} | python fmt.py"]
        allow = [f"Get-Content {rel} -TotalCount 50", f"Get-Content {rel} | Select-Object -Skip 100 -First 50",
                 f"sed -n '1,80p' {rel}", f"rg 暴击 {rel}", f"cat {rel} | head -50",
                 f"python .agents/agentdocs/agentdocs.py show {rel} 2", "cat docs/state/STATE.md", "cat nope.md", "ls docs"]
        for i, cmd in enumerate(deny):
            out = self.codex("pre-read", session_id=f"d{i}", cwd=str(self.root), tool_name="Bash", tool_input={"command": cmd})
            self.assertEqual((out or {}).get("hookSpecificOutput", {}).get("permissionDecision"), "deny", cmd)
        for i, cmd in enumerate(allow):
            self.assertIsNone(self.codex("pre-read", session_id=f"a{i}", cwd=str(self.root), tool_name="Bash",
                                         tool_input={"command": cmd}), cmd)
        # 同一会话第二次整份读放行；没有会话 id 不拦
        self.assertIsNone(self.codex("pre-read", session_id="d0", cwd=str(self.root), tool_input={"command": deny[0]}))
        self.assertIsNone(self.codex("pre-read", cwd=str(self.root), tool_input={"command": deny[0]}))
        # 会话 cwd 是子目录时按 cwd 解析相对路径
        (self.root / "src").mkdir()
        out = self.codex("pre-read", session_id="s9", cwd=str(self.root / "src"), tool_input={"command": f"cat ../{rel}"})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("Select-Object", reason)               # 用 shell 的说法，不提 Read 工具
        self.assertNotIn("Read 的", reason)

    # ---------------------------------------------------------------- restore / sync
    def test_restore(self):
        p = self.root / "AGENTS.md"
        good = p.read_text(encoding="utf-8")
        p.write_text("坏了\n", encoding="utf-8")
        self.tool("restore", "AGENTS.md")
        self.assertEqual(p.read_text(encoding="utf-8"), good)
        self.assertIn("restore 前自动保存", self.doc_log())

    def test_sync_idempotent_and_upgrades_old_hooks(self):
        sp = self.root / ".claude" / "settings.json"
        s = json.loads(sp.read_text(encoding="utf-8"))
        # 模拟 0.1 版的旧命令 + 用户自己的 hook
        s["hooks"]["Stop"] = [{"hooks": [{"type": "command", "shell": "bash", "command": 'python "$CLAUDE_PROJECT_DIR/.agents/agentdocs/agentdocs.py" hook-stop'}]},
                              {"hooks": [{"type": "command", "command": "echo mine"}]}]
        sp.write_text(json.dumps(s), encoding="utf-8")
        # 同时在 .agents/hooks.json 里放一个用户自己的 hook 和旧版 agent-docs，验证 sync 幂等且不破坏用户配置
        hp = self.root / ".agents" / "hooks.json"
        hdata = json.loads(hp.read_text(encoding="utf-8"))
        hdata["my-lint"] = {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "echo lint"}]}]}
        hdata["agent-docs"] = {"Stop": [{"type": "command", "command": "python old.py"}]}
        hp.write_text(json.dumps(hdata), encoding="utf-8")
        for _ in range(2):
            sh([sys.executable, str(TOOL), "-C", str(self.root), "sync"], self.root)
        stop_hooks = [h for g in json.loads(sp.read_text(encoding="utf-8"))["hooks"]["Stop"] for h in g["hooks"]]
        cmds = [h["command"] for h in stop_hooks]
        self.assertEqual(sum("agentdocs" in c for c in cmds), 1)
        ours = next(h for h in stop_hooks if "agentdocs" in h["command"])
        # 不能绑死 bash：Windows 找不到 Git Bash 时 hook 会整个失败
        self.assertNotIn("shell", ours)
        self.assertIn("${CLAUDE_PROJECT_DIR}/", ours["command"])
        self.assertIn("echo mine", cmds)
        self.assertTrue(any(c.endswith("hook claude stop") for c in cmds))
        agy = json.loads(hp.read_text(encoding="utf-8"))
        self.assertIn("my-lint", agy)
        self.assertEqual(len(agy["agent-docs"]["SessionStart"]), 1)
        self.assertEqual(len(agy["agent-docs"]["Stop"]), 1)
        self.assertTrue(agy["agent-docs"]["Stop"][0]["command"].endswith("hook antigravity stop"))

    def test_legacy_commands_still_work(self):
        self.assertEqual(self.tool("hook-stop", input="{}").returncode, 0)

    def test_sync_does_not_downgrade(self):
        """装了好几份技能包时，旧的那份 sync 不能把项目里的新副本覆盖掉。"""
        text = self.copy.read_text(encoding="utf-8")
        newer = re.sub(r'^VERSION = "[^"]+"', 'VERSION = "99.0.0"', text, flags=re.M)
        self.copy.write_text(newer, encoding="utf-8")
        r = sh([sys.executable, str(TOOL), "-C", str(self.root), "sync"], self.root)
        self.assertIn("未覆盖", r.stdout)
        self.assertEqual(self.copy.read_text(encoding="utf-8"), newer)

    def test_check_ignores_unmanaged_dirs_and_checks_docs_data(self):
        cap = self.root / "captures" / "scraped.md"
        cap.parent.mkdir(parents=True)
        cap.write_text("[bad](nope.md)\n", encoding="utf-8")
        self.assertEqual(self.tool("check").returncode, 0)

        data_dir = self.root / "docs" / "data"
        data_dir.mkdir(parents=True)
        (data_dir / "INDEX.md").write_text("# data\n\n- [spec](spec.md)\n", encoding="utf-8")
        (data_dir / "spec.md").write_text("[bad](missing.md)\n", encoding="utf-8")
        with open(self.root / "AGENTS.md", "a", encoding="utf-8") as f:
            f.write("\n- [docs/data/INDEX.md](docs/data/INDEX.md)\n")
        r = self.tool("check", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("docs/data/spec.md", r.stdout)

    def test_check_archive_subindex(self):
        jdir = self.root / "docs" / "state" / "journal"
        jdir.mkdir(parents=True)
        (jdir / "2026-11-01-old.md").write_text("# old\n", encoding="utf-8")
        archive = jdir / "archive-2026-11.md"
        lines = ["# 2026-11 归档\n", "\n", "- [old](2026-11-01-old.md)\n"] + [f"- padding {i}\n" for i in range(45)]
        archive.write_text("".join(lines), encoding="utf-8")

        r = self.tool("check", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("archive-2026-11.md", r.stdout)

        idx = self.root / "docs" / "state" / "INDEX.md"
        idx.write_text(idx.read_text(encoding="utf-8") + "\n- [2026-11 归档](journal/archive-2026-11.md)\n", encoding="utf-8")
        self.assertEqual(self.tool("check").returncode, 0)

        (jdir / "2026-11-02-hidden.md").write_text("# hidden\n", encoding="utf-8")
        state = self.root / "docs" / "state" / "STATE.md"
        state.write_text(state.read_text(encoding="utf-8") + "\n- [hidden](journal/2026-11-02-hidden.md)\n", encoding="utf-8")
        r2 = self.tool("check", check=False)
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("未登记：docs/state/journal/2026-11-02-hidden.md", r2.stdout)


class PathsAndEncodings(ProjectCase):
    """路径带中文 / 空格，文件是 CRLF、带 BOM 或不是 UTF-8。"""
    DIRNAME = "我的 项目"

    def write(self, rel, data):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def test_precommit_rejects_docs_with_non_ascii_names(self):
        """git 默认把中文路径转义成 "docs/\\346…"，按前缀判断会漏掉，文档就进了主仓库。"""
        self.write("docs/state/journal/2026-12-01-主题 一.md", "# x\n")
        sh(["git", "add", "-f", "docs/state/journal/2026-12-01-主题 一.md"], self.root)
        r = sh(["git", "commit", "-qm", "x"], self.root, check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("2026-12-01-主题 一.md", r.stdout + r.stderr)
        # 提示里的命令照抄就能用：没被跟踪的入口不能列进去，否则 git 整条报错
        cmd = re.search(r"处理：(git restore --staged -- .*?)（", r.stdout + r.stderr).group(1)
        sh(cmd.split(), self.root)
        self.assertEqual(sh(["git", "diff", "--cached", "--name-only"], self.root).stdout, "")

    def test_check_reports_tracked_docs_with_working_command(self):
        self.write("docs/state/设计 稿.md", "# x\n")
        sh(["git", "add", "-f", "docs/state/设计 稿.md"], self.root)
        out = self.tool("check", check=False).stdout
        self.assertIn("主仓库仍跟踪受管文档（文档不进主 git）：docs/state/设计 稿.md", out)
        sh(re.search(r"执行 (git rm -r --cached -- .*)", out).group(1).split(), self.root)
        self.assertNotIn("仍跟踪", self.tool("check", check=False).stdout)

    def test_context_shows_non_ascii_changes(self):
        self.write("源码 一.py", "x\n")
        self.write("旧.py", "print('一段足够长、改名后还认得出来的内容')\n")
        sh(["git", "add", "旧.py"], self.root)
        sh(["git", "commit", "-qm", "加文件"], self.root)
        sh(["git", "mv", "旧.py", "新 名.py"], self.root)
        out = self.tool("context").stdout
        self.assertIn("源码 一.py", out)
        self.assertIn("R 新 名.py", out)
        self.assertNotIn("旧.py", out)

    def test_links_with_spaces_and_percent_encoding(self):
        self.write("docs/state/设计 说明.md", "# a\n")
        self.write("docs/state/b (1).md", "# b\n")
        self.write("docs/state/c.md", "# c\n")
        index = self.root / "docs" / "state" / "INDEX.md"
        base = index.read_text(encoding="utf-8")
        index.write_text(base + "\n- [a](设计%20说明.md)\n- [b](<b (1).md>)\n- [c](c.md \"标题\")\n", encoding="utf-8")
        self.assertEqual(self.tool("check").returncode, 0)
        index.write_text(base + "\n- [a](<设计 说明.md>)\n- [b](b%20(1).md)\n- [c](c.md)\n- [外链](HTTPS://example.invalid/x)\n",
                         encoding="utf-8")
        self.assertEqual(self.tool("check").returncode, 0)
        index.write_text(base + "\n- [a](<设计 说明2.md>)\n", encoding="utf-8")
        out = self.tool("check", check=False).stdout
        self.assertIn("死链：docs/state/INDEX.md → 设计 说明2.md", out)
        self.assertIn("未登记：docs/state/设计 说明.md", out)

    def test_check_skips_tool_dirs_inside_docs(self):
        self.write("docs/.obsidian/x.md", "[坏](nope.md)\n")
        self.write("docs/node_modules/pkg/README.md", "[坏](nope.md)\n")
        self.assertEqual(self.tool("check").returncode, 0)

    def test_non_utf8_doc_is_reported_and_never_blocks_main_commit(self):
        self.write("docs/state/STATE.md", "# 项目当前状态\n".encode("gbk"))
        r = self.tool("check", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("编码不是 UTF-8：docs/state/STATE.md", r.stdout)
        (self.root / "app.py").write_text("print(2)\n", encoding="utf-8")
        sh(["git", "commit", "-qam", "code"], self.root)
        self.assertIn("additionalContext", self.tool("hook", "claude", "session-start", input="{}").stdout)
        self.assertEqual(json.loads(self.tool("hook", "claude", "stop", input="{}").stdout)["decision"], "block")

    def test_mode_switch_keeps_crlf_and_bom(self):
        gi, agents = self.root / ".gitignore", self.root / "AGENTS.md"
        gi.write_bytes("# 我的\n*.log\n".encode("gbk") + gi.read_bytes() + b"build/\n")
        for p in (gi, agents):
            p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
        agents.write_bytes(b"\xef\xbb\xbf" + agents.read_bytes())
        before = gi.read_bytes(), agents.read_bytes()
        self.tool("track-docs", "on")
        self.assertNotEqual((gi.read_bytes(), agents.read_bytes()), before)
        for p in (gi, agents):
            self.assertEqual(p.read_bytes().count(b"\n"), p.read_bytes().count(b"\r\n"), p)
        self.assertTrue(gi.read_bytes().startswith("# 我的\r\n*.log\r\n".encode("gbk")))
        self.assertTrue(gi.read_bytes().endswith(b"build/\r\n"))
        self.tool("track-docs", "off")
        self.assertEqual((gi.read_bytes(), agents.read_bytes()), before)   # 来回切一次，逐字节还原

    def test_gitignore_without_trailing_newline(self):
        gi = self.root / ".gitignore"
        gi.write_bytes(b"*.log")
        self.sync()
        lines = gi.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "*.log")
        self.assertIn("/AGENTS.md", lines)
        once = gi.read_bytes()
        self.sync()
        self.assertEqual(gi.read_bytes(), once)

    def test_hook_configs_keep_bom_crlf_and_user_formatting(self):
        sp = self.write(".claude/settings.json", b'\xef\xbb\xbf{\r\n    "env": {"A": "\xe4\xb8\xad"}\r\n}\r\n')
        self.tool("install-hooks", "--only", "claude")
        raw = sp.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf{"))
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        data = json.loads(raw.decode("utf-8-sig"))
        self.assertEqual(data["env"], {"A": "中"})
        self.assertIn("Stop", data["hooks"])
        # 内容没变就不重写：用户自己的缩进保得住
        mine = json.dumps(data, ensure_ascii=False, indent=8).encode("utf-8")
        sp.write_bytes(mine)
        self.tool("install-hooks", "--only", "claude")
        self.assertEqual(sp.read_bytes(), mine)

    def test_unreadable_hook_config_is_left_alone(self):
        bad = b'{ // \xe6\xb3\xa8\n  "env": {}, }\n'
        self.write(".claude/settings.json", bad)
        odd = b'{"hooks": {"Stop": "nope"}}'
        self.write(".codex/hooks.json", odd)
        r = self.tool("install-hooks", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("不是合法的 JSON", r.stdout)
        self.assertIn("结构看不懂", r.stdout)
        self.assertIn("[git] .git/hooks/pre-commit", r.stdout)     # 其他工具照装
        self.assertEqual((self.root / ".claude/settings.json").read_bytes(), bad)
        self.assertEqual((self.root / ".codex/hooks.json").read_bytes(), odd)
        self.assertIn("已快照", self.sync().stdout)                 # sync 也不会半途崩掉

    def test_users_own_call_to_the_tool_survives_sync(self):
        sp = self.root / ".claude" / "settings.json"
        data = json.loads(sp.read_text(encoding="utf-8"))
        mine = {"hooks": [{"type": "command", "command": "python .agents/agentdocs/agentdocs.py snapshot -m mine"}]}
        data["hooks"]["Stop"].append(mine)
        sp.write_text(json.dumps(data), encoding="utf-8")
        self.sync()
        stop = json.loads(sp.read_text(encoding="utf-8"))["hooks"]["Stop"]
        self.assertIn(mine, stop)
        self.assertEqual(len(stop), 2)

    # ---------------------------------------------------------------- toc / show / find
    def test_show_bare_number_is_a_section(self):
        self.write("docs/state/d.md", "# T\n\n导语\n\n## 1. one\n第一节\n\n## 2. two\n第二节\n")
        out = self.tool("show", "docs/state/d.md", "2").stdout
        self.assertIn("第二节", out)
        self.assertNotIn("第一节", out)
        self.assertIn("    3  导语", self.tool("show", "docs/state/d.md", "3").stdout)   # 没有第 3 节：当行号
        self.assertIn("    2  ", self.tool("show", "docs/state/d.md", "L2").stdout)
        r = self.tool("show", "docs/state/d.md", "L99", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("只有 9 行", r.stdout)

    def test_outline_fences_and_line_numbers(self):
        self.write("docs/state/d.md", "\ufeff# T\n\n```x``` 行内\n\f换\u2028页\n## 二\n````md\n```\n## 不是标题\n```\n## 也不是\n````\n## 三\n")
        out = self.tool("toc", "docs/state/d.md").stdout
        self.assertIn("（12 行）", out)
        self.assertIn("L1-12  # T", out)          # BOM 后面的标题也认得
        self.assertIn("L5-11  ## 二", out)
        self.assertIn("L12-12  ## 三", out)
        self.assertNotIn("不是", out)

    def test_find_in_missing_path(self):
        r = self.tool("find", "x", "docs/没有这个", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("找不到路径", r.stdout)


class PreCommit(ProjectCase):
    """git pre-commit 只该拦文档：不能覆盖用户的脚本，也不能让人提交不了。"""
    DIRNAME = "我的 项目"

    def setUp(self):
        super().setUp()
        self.pc = self.root / ".git" / "hooks" / "pre-commit"

    def test_users_script_with_our_line_is_not_overwritten(self):
        """0.5 及以前：照提示把那一行加进自己的 pre-commit 后，下次 sync 会把整个文件换掉。"""
        line = "python .agents/agentdocs/agentdocs.py hook git pre-commit || exit 1"
        mine = f"#!/bin/sh\necho lint-ran\n{line}\n"
        self.pc.write_text("#!/bin/sh\necho lint-ran\n", encoding="utf-8", newline="\n")
        self.assertIn(line, self.sync().stdout)           # 提示里给出的就是这一行
        self.pc.write_text(mine, encoding="utf-8", newline="\n")
        self.assertIn("没有改动", self.sync().stdout)
        self.assertEqual(self.pc.read_text(encoding="utf-8"), mine)
        if shutil.which("python"):
            sh(["git", "add", "-f", "AGENTS.md"], self.root)
            r = sh(["git", "commit", "-qm", "x"], self.root, check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("lint-ran", r.stdout + r.stderr)

    def test_old_generated_script_is_upgraded(self):
        for cmd in ("hook git pre-commit", "pre-commit"):
            self.pc.write_text("#!/bin/sh\n# agent-docs\nexec python \"$(git rev-parse --show-toplevel)/.agents/agentdocs/agentdocs.py\" "
                               + cmd + "\n", encoding="utf-8", newline="\n")
            self.sync()
            self.assertIn("--git-common-dir", self.pc.read_text(encoding="utf-8"))

    def test_custom_hooks_path_is_left_alone(self):
        self.pc.unlink()
        sh(["git", "config", "core.hooksPath", "my-hooks"], self.root)
        self.assertIn("core.hooksPath", self.sync().stdout)
        self.assertFalse(self.pc.exists())
        self.assertFalse((self.root / "my-hooks").exists())

    def test_commit_in_linked_worktree(self):
        """git worktree 里没有工具副本：以前每次提交都报 can't open file 并被拦下。"""
        sh(["git", "commit", "-qam", "ignore", "--allow-empty"], self.root)
        wt = self.tmp / "工作 树"
        sh(["git", "worktree", "add", "-q", str(wt), "-b", "wt"], self.root)
        (wt / "app.py").write_text("print(2)\n", encoding="utf-8")
        sh(["git", "commit", "-qam", "code"], wt)
        self.assertFalse((wt / ".agentdocs.git").exists())
        (wt / "docs").mkdir()
        (wt / "docs" / "说明.md").write_text("# x\n", encoding="utf-8")
        sh(["git", "add", "-f", "docs"], wt)
        r = sh(["git", "commit", "-qm", "docs"], wt, check=False)       # 文档照样拦
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("docs/说明.md", r.stdout + r.stderr)

    def test_commit_after_tool_is_deleted(self):
        rmtree(self.root / ".agents")
        (self.root / "app.py").write_text("print(2)\n", encoding="utf-8")
        sh(["git", "commit", "-qam", "code"], self.root)

    def fake_path(self, *names):
        """只有指定名字的 Python 的 PATH（外加 git）。"""
        d = self.tmp / "bin"
        d.mkdir()
        for name in names:
            if sys.platform == "win32":
                (d / f"{name}.bat").write_text(f'@"{sys.executable}" %*\r\n', encoding="utf-8")
            sh_file = d / name
            sh_file.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n', encoding="utf-8", newline="\n")
            sh_file.chmod(0o755)
        if sys.platform == "win32":
            return os.pathsep.join([str(d), str(Path(shutil.which("git")).parent)])
        for tool in ("git", "sh", "dirname"):
            os.symlink(shutil.which(tool), d / tool)
        return str(d)

    def test_only_python3_on_path(self):
        """macOS 和不少 Linux 没有 python 这个命令，只有 python3。"""
        env = {**ENV, "PATH": self.fake_path("python3")}
        r = subprocess.run([sys.executable, str(self.copy), "install-hooks"], cwd=self.root, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        settings = json.loads((self.root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertTrue(settings["hooks"]["Stop"][0]["hooks"][0]["command"].startswith('python3 "'))
        if sys.platform != "win32":      # Git for Windows 会把自己的目录塞进 PATH，挡不住真的 python
            for name, blocked in (("app.py", False), ("AGENTS.md", True)):
                with open(self.root / name, "a", encoding="utf-8") as f:
                    f.write("# x\n")
                subprocess.run(["git", "add", "-f", name], cwd=self.root, env=env, check=True)
                r = subprocess.run(["git", "commit", "-qm", "x"], cwd=self.root, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode != 0, blocked, r.stdout + r.stderr)

    def test_python_command_is_stable_when_python_exists(self):
        env = {**ENV, "PATH": self.fake_path("python", "python3")}
        subprocess.run([sys.executable, str(self.copy), "install-hooks"], cwd=self.root, env=env, check=True, capture_output=True)
        settings = json.loads((self.root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertTrue(settings["hooks"]["Stop"][0]["hooks"][0]["command"].startswith('python "'))


class HooksOff(ProjectCase):
    """关闭与移除：hooks 和 handoff 技能要删得干净，只删自己的，之后 sync 不能又装回来。"""
    DIRNAME = "我的 项目"
    CONFIGS = [".claude/settings.json", ".agents/hooks.json", ".codex/hooks.json"]
    HANDOFF = [".agents/skills/handoff/SKILL.md", ".claude/skills/handoff/SKILL.md"]

    def setUp(self):
        super().setUp()
        self.tool("install-hooks", "--only", "codex")     # 没装 Codex 的机器上 init 不会装它
        self.pc = self.root / ".git" / "hooks" / "pre-commit"

    def installed(self):
        out = [c for c in self.CONFIGS if (self.root / c).exists() and "agentdocs.py" in (self.root / c).read_text(encoding="utf-8")]
        return out + ["pre-commit"] * self.pc.exists()

    def test_uninstall_all_and_sync_keeps_it_off(self):
        self.assertEqual(self.installed(), self.CONFIGS + ["pre-commit"])
        for _ in range(2):     # 重复执行也没事
            r = self.tool("uninstall-hooks", "--handoff")
            self.assertNotIn("可能还在说", r.stdout)       # 新模板的说法卸载后仍然成立，不用人改
            for f in self.CONFIGS + self.HANDOFF:
                self.assertFalse((self.root / f).exists(), f)
            self.assertFalse(self.pc.exists())
            self.assertFalse((self.root / ".codex").exists())       # 不留空目录
            self.assertFalse((self.root / ".claude").exists())
        self.assertNotIn("handoff", (self.root / "CLAUDE.md").read_text(encoding="utf-8"))
        out = self.sync().stdout
        self.assertIn("已用 uninstall-hooks 关掉", out)
        sh([sys.executable, str(TOOL), "-C", str(self.root), "init", "--name", "demo"], self.root)
        self.assertEqual(self.installed(), [])
        self.assertFalse(any((self.root / f).exists() for f in self.HANDOFF))
        self.assertEqual(self.tool("check").returncode, 0)            # 文档体系本身照常用
        with open(self.root / "docs" / "state" / "STATE.md", "a", encoding="utf-8") as f:
            f.write("x\n")
        self.assertIn("已快照", self.tool("snapshot").stdout)

    def test_install_hooks_turns_them_back_on(self):
        self.tool("uninstall-hooks")
        self.tool("install-hooks", "--only", "claude")
        self.sync()
        self.assertEqual(self.installed(), [".claude/settings.json"])
        self.tool("install-hooks", "--only", "antigravity,codex,git")
        self.assertEqual(self.installed(), self.CONFIGS + ["pre-commit"])
        self.assertFalse((self.root / ".agents" / "agentdocs" / "disabled").exists())

    def test_only_selected(self):
        self.tool("uninstall-hooks", "--only", "claude,git")
        self.assertEqual(self.installed(), [".agents/hooks.json", ".codex/hooks.json"])
        self.assertTrue(all((self.root / f).exists() for f in self.HANDOFF))
        self.sync()
        self.assertEqual(self.installed(), [".agents/hooks.json", ".codex/hooks.json"])
        self.assertEqual(self.tool("uninstall-hooks", "--only", "nope", check=False).returncode, 2)

    def test_keeps_everything_that_is_not_ours(self):
        mine = {"type": "command", "command": "echo mine"}
        sp, cp, hp = (self.root / c for c in (self.CONFIGS[0], self.CONFIGS[2], self.CONFIGS[1]))
        for p in (sp, cp):
            d = json.loads(p.read_text(encoding="utf-8"))
            d["hooks"]["Stop"][0]["hooks"].append(mine)                  # 和我们的在同一组里
            d["hooks"]["PostToolUse"] = [{"matcher": "Edit", "hooks": [mine]}]
            d["model"] = "x"
            p.write_text(json.dumps(d), encoding="utf-8")
        d = json.loads(hp.read_text(encoding="utf-8"))
        d["my-lint"] = {"Stop": [mine]}
        hp.write_text(json.dumps(d), encoding="utf-8")
        script = "#!/bin/sh\necho lint\npython .agents/agentdocs/agentdocs.py hook git pre-commit || exit 1\n"
        self.pc.write_text(script, encoding="utf-8", newline="\n")
        skill = self.root / self.HANDOFF[1]
        skill.write_text("---\nname: handoff\n---\n我自己的\n", encoding="utf-8")
        (self.root / ".agents/skills/handoff/notes.md").write_text("我的笔记\n", encoding="utf-8")
        out = self.tool("uninstall-hooks", "--handoff").stdout
        left = {"hooks": {"Stop": [{"hooks": [mine]}], "PostToolUse": [{"matcher": "Edit", "hooks": [mine]}]}, "model": "x"}
        for p in (sp, cp):
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), left)
        self.assertEqual(json.loads(hp.read_text(encoding="utf-8")), {"my-lint": {"Stop": [mine]}})
        self.assertEqual(self.pc.read_text(encoding="utf-8"), script)
        self.assertIn("请手动删掉", out)
        self.assertIn("不是 agent-docs 生成的，没动", out)
        self.assertIn("我自己的", skill.read_text(encoding="utf-8"))
        self.assertTrue((self.root / ".agents/skills/handoff/notes.md").exists())

    def test_handoff_can_be_recovered(self):
        p = self.root / self.HANDOFF[0]
        p.write_text(p.read_text(encoding="utf-8") + "\n我加的一步\n", encoding="utf-8")
        text = p.read_text(encoding="utf-8")
        out = self.tool("uninstall-hooks", "--only", "claude", "--handoff").stdout
        self.assertFalse(p.exists())
        args = re.search(r"要找回：(restore \.agents/\S+ \w+)）", out).group(1).split()
        self.tool(*args)
        self.assertEqual(p.read_text(encoding="utf-8"), text)

    def test_handoff_is_kept_when_it_cannot_be_saved(self):
        (self.root / ".agentdocs.git" / "HEAD").write_bytes(b"\0" * 20)
        r = self.tool("uninstall-hooks", "--handoff", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.installed(), [])            # 快照坏了也要能关掉 hooks
        self.assertTrue(all((self.root / f).exists() for f in self.HANDOFF))
        self.assertIn("没有全部关掉", r.stdout)

    def test_hand_removed_hooks_stay_removed_on_sync(self):
        """用户手动删过（配置留成 {}，或只剩自己的内容）：升级时不能悄悄装回来。"""
        for c in self.CONFIGS:
            (self.root / c).write_text("{}\n", encoding="utf-8")
        for f in self.HANDOFF:
            (self.root / f).unlink()
        self.pc.unlink()
        for _ in range(2):
            out = self.sync().stdout
            self.assertEqual(out.count("被手动删过"), 3)
            self.assertEqual(self.installed(), ["pre-commit"])       # .git/hooks 不随克隆走，缺了就补
            self.assertFalse(any((self.root / f).exists() for f in self.HANDOFF))
        for c in self.CONFIGS:
            self.assertEqual((self.root / c).read_text(encoding="utf-8"), "{}\n")

    def test_old_wording_is_corrected(self):
        """0.4 / 0.5 生成的 AGENTS.md 写着"会自动注入"，卸掉 hooks 后照着做就会漏读 STATE。"""
        agents, meta = self.root / "AGENTS.md", self.root / "docs" / "meta" / "maintenance.md"
        old_step = ("Claude Code / Antigravity 开会话时自动注入 [STATE.md](docs/state/STATE.md)（含「目标与总体规划」）、最近几条决策和实时 git 信息；"
                    "**其他工具先跑** `python .agents/agentdocs/agentdocs.py context`")
        fresh = agents.read_text(encoding="utf-8")
        step = re.search(r"\*\*拿全局\*\*：(.*?)。标了", fresh).group(1)
        old = fresh.replace(step, old_step) + "\n1. 读 STATE（Claude Code / Antigravity 会自动注入）\n2. 我写的：Claude 会自动注入一切\n"
        agents.write_text(old.replace("\n", "\r\n"), encoding="utf-8", newline="")
        meta.write_text(meta.read_text(encoding="utf-8").replace(
            "装了 hooks 的工具每回合结束自动快照，主仓库每次 commit 也会快照，没装 hooks 的在收尾时手动 snapshot",
            "Claude Code / Antigravity 每回合结束自动快照，主仓库每次 commit 也会快照，其他工具在收尾时手动 snapshot"), encoding="utf-8")
        out = self.tool("uninstall-hooks").stdout
        want = fresh + "\n1. 读 STATE\n2. 我写的：Claude 会自动注入一切\n"
        self.assertEqual(agents.read_bytes().decode("utf-8"), want.replace("\n", "\r\n"))
        self.assertIn("没装 hooks 的在收尾时手动 snapshot", meta.read_text(encoding="utf-8"))
        self.assertRegex(out, r"AGENTS\.md:\d+  2\. 我写的")       # 认不准的只列出来
        self.assertNotIn("AGENTS.md:1 ", out)

    def test_setting_travels_with_tracked_docs(self):
        self.tool("uninstall-hooks", "--only", "claude")
        self.tool("track-docs", "on")
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "docs in"], self.root)
        clone = self.tmp / "clone"
        sh(["git", "clone", "-q", str(self.root), str(clone)], self.tmp)
        sh([sys.executable, str(TOOL), "-C", str(clone), "sync"], clone)
        self.assertFalse((clone / ".claude" / "settings.json").exists())

    def test_leftover_hooks_can_be_removed_after_tool_is_gone(self):
        rmtree(self.root / ".agents")
        rmtree(self.root / ".agentdocs.git")
        sh([sys.executable, str(TOOL), "-C", str(self.root), "uninstall-hooks"], self.root)
        self.assertEqual(self.installed(), [])
        self.assertFalse((self.root / ".agents").exists())
        self.assertFalse((self.root / ".agentdocs.git").exists())


class DocRepo(ProjectCase):
    """.agentdocs.git 损坏、被占用、受用户 git 配置影响时：说清楚、不丢东西、不连累主仓库。"""
    DIRNAME = "我的 项目"

    def setUp(self):
        super().setUp()
        self.gd = self.root / ".agentdocs.git"
        self.state = self.root / "docs" / "state" / "STATE.md"

    def edit_state(self, text="改动\n"):
        with open(self.state, "a", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def with_config(self, *args, env=None, **config):
        """带着某些全局 git 配置跑工具。"""
        extra = {"GIT_CONFIG_COUNT": str(len(config))}
        for i, (k, v) in enumerate(config.items()):
            extra |= {f"GIT_CONFIG_KEY_{i}": k.replace("__", "."), f"GIT_CONFIG_VALUE_{i}": v}
        return subprocess.run([sys.executable, str(self.copy), *args], cwd=self.root, input="{}", capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env={**(env or ENV), **extra})

    def test_stale_lock_is_explained_and_does_not_block_main_commit(self):
        self.edit_state()
        lock = self.gd / "index.lock"
        lock.write_text("", encoding="utf-8")
        r = self.tool("snapshot", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("快照失败", r.stdout)
        self.assertIn(".agentdocs.git/index.lock", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        (self.root / "app.py").write_text("print(2)\n", encoding="utf-8")
        r = sh(["git", "commit", "-qam", "code"], self.root)
        self.assertIn("不影响这次提交", r.stderr)
        before = self.state.read_bytes()
        r = self.tool("restore", "docs/state/STATE.md", check=False)      # 存不下当前内容就不能恢复
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertTrue(lock.exists())                                    # 不替用户删锁
        lock.unlink()
        self.assertIn("已快照", self.tool("snapshot").stdout)

    def test_short_lock_is_waited_out(self):
        self.edit_state()
        lock = self.gd / "index.lock"
        lock.write_text("", encoding="utf-8")
        timer = threading.Timer(1.5, lock.unlink)
        timer.start()
        try:
            self.assertIn("已快照", self.tool("snapshot").stdout)
        finally:
            timer.join()

    def test_half_created_repo_is_completed(self):
        rmtree(self.gd)
        self.gd.mkdir()
        self.assertIn("已快照", self.tool("snapshot").stdout)

    def test_missing_head_reconnects_history(self):
        old = self.doc_log()
        sh(["git", f"--git-dir={self.gd}", "branch", "-m", "以前的分支"], self.root)
        (self.gd / "HEAD").unlink()
        self.edit_state()
        self.assertIn("已快照", self.tool("snapshot").stdout)
        self.assertIn(old.strip(), self.doc_log())

    def test_corrupt_repo_is_reported_and_kept(self):
        self.edit_state()
        (self.gd / "HEAD").write_bytes(b"\0" * 20)
        files = sorted(p.relative_to(self.gd) for p in self.gd.rglob("*") if p.is_file())
        for args in (["snapshot"], ["restore", "AGENTS.md"]):
            r = self.tool(*args, check=False)
            self.assertEqual(r.returncode, 1)
            self.assertIn("快照失败", r.stdout)
            self.assertIn("挪到项目外面留底", r.stdout)
            self.assertNotIn("Traceback", r.stdout + r.stderr)
        self.assertIn("快照失败", json.loads(self.tool("hook", "claude", "stop", input="{}").stdout)["reason"])
        (self.root / "app.py").write_text("print(2)\n", encoding="utf-8")
        sh(["git", "commit", "-qam", "code"], self.root)
        self.assertEqual(sorted(p.relative_to(self.gd) for p in self.gd.rglob("*") if p.is_file()), files)

    def test_snapshot_is_byte_exact_despite_gitattributes(self):
        (self.root / ".gitattributes").write_text("* text=auto eol=lf\n*.md filter=没有这个\n", encoding="utf-8")
        raw = b"\xef\xbb\xbf" + self.state.read_bytes().replace(b"\n", b"\r\n")
        self.state.write_bytes(raw)
        self.tool("snapshot")
        self.state.write_bytes(b"bad\n")
        self.tool("restore", "docs/state/STATE.md")
        self.assertEqual(self.state.read_bytes(), raw)

    def test_works_without_git_identity(self):
        env = {k: v for k, v in ENV.items() if not k.startswith(("GIT_AUTHOR", "GIT_COMMITTER"))}
        env |= {"HOME": str(self.tmp), "USERPROFILE": str(self.tmp), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.edit_state()
        r = self.with_config("snapshot", env=env, user__useConfigOnly="true")
        self.assertIn("已快照", r.stdout, r.stderr)

    def test_ignores_users_signing_hooks_and_log_encoding(self):
        hooks = self.tmp / "全局 hooks"
        hooks.mkdir()
        for name in ("prepare-commit-msg", "post-commit"):
            (hooks / name).write_text("#!/bin/sh\ntouch \"$(git rev-parse --show-toplevel)/hook-ran\"\nexit 1\n", encoding="utf-8", newline="\n")
            (hooks / name).chmod(0o755)
        conf = dict(commit__gpgsign="true", gpg__program="no-such-gpg", core__hooksPath=hooks.as_posix(),
                    i18n__logOutputEncoding="gbk", log__showSignature="true")
        good = (self.root / "AGENTS.md").read_bytes()
        for bad in ("坏一", "坏二"):    # 第二次恢复时，最近一次快照是"restore 前自动保存"，不能恢复成它
            (self.root / "AGENTS.md").write_text(bad, encoding="utf-8")
            r = self.with_config("restore", "AGENTS.md", **conf)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.root / "AGENTS.md").read_bytes(), good)
        self.assertFalse((self.root / "hook-ran").exists())

    def test_restore_path_is_literal(self):
        for name in ("[a].md", "a.md"):
            (self.root / "docs" / "state" / name).write_text("好\n", encoding="utf-8")
        index = self.root / "docs" / "state" / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8") + "\n- [1](<[a].md>)\n- [2](a.md)\n", encoding="utf-8")
        self.tool("snapshot")
        for name in ("[a].md", "a.md"):
            (self.root / "docs" / "state" / name).write_text("坏\n", encoding="utf-8")
        self.tool("restore", "docs/state/[a].md")
        self.assertEqual((self.root / "docs/state/[a].md").read_text(encoding="utf-8"), "好\n")
        self.assertEqual((self.root / "docs/state/a.md").read_text(encoding="utf-8"), "坏\n")

    def test_restore_without_repo_creates_nothing(self):
        rmtree(self.gd)
        r = self.tool("restore", "AGENTS.md", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("还没有快照", r.stdout)
        self.assertFalse(self.gd.exists())

    def test_antigravity_stop_cannot_loop_without_docrepo(self):
        """没有 .agentdocs.git 就记不住"上次拦过"：文档有错时只能在第一次执行拦，否则永远停不下来。"""
        self.break_docs()
        rmtree(self.gd)
        base = {"conversationId": "c1", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True}
        got = [json.loads(self.tool("hook", "antigravity", "stop", input=json.dumps({**base, "executionNum": n})).stdout)["decision"]
               for n in range(3)]
        self.assertEqual(got, ["continue", "allow", "allow"])

    def test_non_git_project(self):
        root = self.tmp / "不是 git"
        root.mkdir()
        out = sh([sys.executable, str(TOOL), "-C", str(root), "init", "--name", "x"], root).stdout
        self.assertIn("[git] 未检测到，跳过", out)
        self.assertIn("已快照", out)
        copy = str(root / ".agents" / "agentdocs" / "agentdocs.py")
        for args in (["check"], ["context"], ["track-docs", "on"], ["track-docs", "off"], ["snapshot"]):
            sh([sys.executable, copy, *args], root)
        for event in ("session-start", "stop"):
            sh([sys.executable, copy, "hook", "claude", event], root, input='{"session_id": "s"}')


class Skill(unittest.TestCase):
    """技能包：自包含、可装到任意 harness 的技能目录、装好的那份能独立 init。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentdocs-skill-"))
        self.addCleanup(rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {**ENV, "HOME": str(self.home), "USERPROFILE": str(self.home)}

    def run_tool(self, tool, *args, check=True):
        r = subprocess.run([sys.executable, str(tool), *args], cwd=self.tmp, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=self.env)
        if check and r.returncode != 0:
            raise AssertionError(f"{args} 失败（{r.returncode}）：\n{r.stdout}\n{r.stderr}")
        return r

    def test_skill_md_frontmatter(self):
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        fm = text.split("---", 2)[1]
        self.assertRegex(fm, r"(?m)^name: agent-docs-init$")
        self.assertRegex(fm, r"(?m)^description: .{20,1024}$")
        version = re.search(r'^VERSION = "([^"]+)"', TOOL.read_text(encoding="utf-8"), re.M).group(1)
        self.assertIn(f'version: "{version}"', fm)
        self.assertNotIn("{{", text)  # 不再是模板：装到哪都原样可用

    def test_default_targets(self):
        self.run_tool(TOOL, "install-skill")
        for base in [".claude/skills", ".agents/skills"]:
            d = self.home / base / "agent-docs-init"
            self.assertTrue((d / "SKILL.md").exists(), d)
            self.assertTrue((d / "scripts" / "agentdocs.py").exists())
            self.assertTrue((d / "assets" / "project" / "AGENTS.md.tmpl").exists())
            self.assertFalse(list(d.rglob("__pycache__")))

    def test_install_dir_replaces_old_and_spares_foreign(self):
        old = self.tmp / "skills" / "agent-docs-init"
        old.mkdir(parents=True)
        (old / "SKILL.md").write_text("---\nname: agent-docs-init\ndescription: 0.2 版\n---\n", encoding="utf-8")
        foreign = self.tmp / "other" / "agent-docs-init"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("---\nname: something-else\n---\n", encoding="utf-8")
        for _ in range(2):
            r = self.run_tool(TOOL, "install-skill", "--dir", str(old.parent), "--dir", str(foreign.parent))
        self.assertIn("未覆盖", r.stdout)
        self.assertTrue((old / "scripts" / "agentdocs.py").exists())
        self.assertNotIn("0.2 版", (old / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("something-else", (foreign / "SKILL.md").read_text(encoding="utf-8"))
        self.assertFalse((self.home / ".claude").exists())  # 只给 --dir 时不装默认目标

    def test_mistyped_root_is_not_created(self):
        for cmd in ("init", "sync", "check"):
            r = self.run_tool(TOOL, "-C", str(self.tmp / "写错了"), cmd, check=False)
            self.assertEqual(r.returncode, 2)
            self.assertIn("没有这个目录", r.stdout)
        self.assertFalse((self.tmp / "写错了").exists())

    def test_unknown_target(self):
        self.assertEqual(self.run_tool(TOOL, "install-skill", "--to", "nope", check=False).returncode, 2)

    def test_installed_copy_is_self_contained(self):
        self.run_tool(TOOL, "install-skill", "--dir", str(self.tmp / "skills"))
        installed = self.tmp / "skills" / "agent-docs-init" / "scripts" / "agentdocs.py"
        root = self.tmp / "proj"
        root.mkdir()
        sh(["git", "init", "-q"], root)
        self.run_tool(installed, "-C", str(root), "init", "--name", "proj")
        self.assertTrue((root / "AGENTS.md").exists())
        self.assertEqual(self.run_tool(root / ".agents" / "agentdocs" / "agentdocs.py", "check").returncode, 0)
        # 装好的那份也能再往别处装
        self.run_tool(installed, "install-skill", "--to", "gemini,antigravity")
        self.assertTrue((self.home / ".gemini" / "skills" / "agent-docs-init" / "SKILL.md").exists())
        self.assertTrue((self.home / ".gemini" / "config" / "skills" / "agent-docs-init" / "SKILL.md").exists())

    def test_legacy_entry_point(self):
        """老用法 python <agent-docs>/agentdocs.py 仍然能用。"""
        self.assertEqual(self.run_tool(SHIM, "version").stdout.strip(),
                         self.run_tool(TOOL, "version").stdout.strip())

    def test_install_updates_junction_or_symlink_target(self):
        lib = self.tmp / "lib" / "agent-docs-init"
        lib.mkdir(parents=True)
        (lib / "SKILL.md").write_text("---\nname: agent-docs-init\ndescription: 0.2 版\n---\n", encoding="utf-8")
        linked_dir = self.tmp / "linked_skills"
        linked_dir.mkdir(parents=True)
        link = linked_dir / "agent-docs-init"
        if sys.platform == "win32":
            sh(["cmd", "/c", "mklink", "/J", str(link), str(lib)], self.tmp)
        else:
            os.symlink(lib, link, target_is_directory=True)
        r = self.run_tool(TOOL, "install-skill", "--dir", str(linked_dir))
        self.assertEqual(r.returncode, 0)
        self.assertTrue(link.is_symlink() or getattr(os.lstat(link), "st_reparse_tag", 0))   # 链接还在（is_junction 要 3.12）
        self.assertTrue((lib / "scripts" / "agentdocs.py").exists())
        version = re.search(r'^VERSION = "([^"]+)"', TOOL.read_text(encoding="utf-8"), re.M).group(1)
        self.assertEqual(self.run_tool(lib / "scripts" / "agentdocs.py", "version").stdout.strip(), version)

    def test_failed_install_keeps_the_old_skill(self):
        """旧目录换不下来时，原来那份要完好，也不留半成品。"""
        skills = self.tmp / "技能 目录"
        self.run_tool(TOOL, "install-skill", "--dir", str(skills))
        d = skills / "agent-docs-init"
        (d / "scripts" / "agentdocs.py").write_text('VERSION = "0.1.0"\n', encoding="utf-8")
        before = sorted(p.relative_to(d) for p in d.rglob("*"))
        # 有进程的工作目录在里面时，Windows 不让改名；别的系统用只读父目录
        if sys.platform == "win32":
            hold = subprocess.Popen([sys.executable, "-c", "input()"], cwd=d, stdin=subprocess.PIPE)
        else:
            if os.geteuid() == 0:
                self.skipTest("root 不受目录权限限制")
            skills.chmod(0o500)
        try:
            r = self.run_tool(TOOL, "install-skill", "--dir", str(skills), check=False)
        finally:
            if sys.platform == "win32":
                hold.communicate(b"\n")
            else:
                skills.chmod(0o700)
        self.assertEqual(r.returncode, 1)
        self.assertIn("没装成", r.stdout)
        self.assertEqual(sorted(p.relative_to(d) for p in d.rglob("*")), before)
        self.assertEqual([p.name for p in skills.iterdir()], ["agent-docs-init"])
        self.run_tool(TOOL, "install-skill", "--dir", str(skills))
        self.assertNotIn("0.1.0", (d / "scripts" / "agentdocs.py").read_text(encoding="utf-8")[:200])


if __name__ == "__main__":
    unittest.main()
