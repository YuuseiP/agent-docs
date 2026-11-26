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
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
SKILL = HOME / "skills" / "agent-docs-init"
TOOL = SKILL / "scripts" / "agentdocs.py"
SHIM = HOME / "agentdocs.py"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "PYTHONUTF8": "1"}


def sh(args, cwd, input=None, check=True):
    r = subprocess.run(args, cwd=cwd, input=input, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV)
    if check and r.returncode != 0:
        raise AssertionError(f"{args} 失败（{r.returncode}）：\n{r.stdout}\n{r.stderr}")
    return r


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentdocs-test-"))
        self.root = self.tmp / "demo"
        self.root.mkdir()
        sh(["git", "init", "-q"], self.root)
        (self.root / "app.py").write_text("print(1)\n", encoding="utf-8")
        sh(["git", "add", "-A"], self.root)
        sh(["git", "commit", "-qm", "init"], self.root)
        sh([sys.executable, str(TOOL), "-C", str(self.root), "init", "--name", "demo"], self.root)
        self.copy = self.root / ".agents" / "agentdocs" / "agentdocs.py"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tool(self, *args, input=None, check=True):
        return sh([sys.executable, str(self.copy), *args], self.root, input=input, check=check)

    def doc_log(self):
        return self.tool("log").stdout

    def main_tracked(self):
        return sh(["git", "ls-files"], self.root).stdout.split()

    def break_docs(self):
        with open(self.root / "AGENTS.md", "a", encoding="utf-8") as f:
            f.write("\n[坏链](docs/nope.md)\n")

    # ---------------------------------------------------------------- init
    def test_init(self):
        self.assertTrue(self.copy.exists())
        self.assertIn("init", self.doc_log())
        gi = (self.root / ".gitignore").read_text(encoding="utf-8")
        for line in ["/AGENTS.md", "/docs/", "/.claude/", "/.agentdocs.git/"]:
            self.assertIn(line, gi)
        self.assertEqual(self.tool("check").returncode, 0)
        settings = json.loads((self.root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(settings["hooks"]), {"SessionStart", "Stop"})
        agy_hooks = json.loads((self.root / ".agents" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("agent-docs", agy_hooks)
        self.assertEqual(set(agy_hooks["agent-docs"]), {"SessionStart", "Stop"})
        self.assertIn("hook antigravity session-start", agy_hooks["agent-docs"]["SessionStart"][0]["command"])
        self.assertIn("hook antigravity stop", agy_hooks["agent-docs"]["Stop"][0]["command"])
        self.assertIn("hook git pre-commit", (self.root / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8"))
        self.assertIn("交付前必测", (self.root / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("AGENTS.md §3", (self.root / ".agents" / "skills" / "handoff" / "SKILL.md").read_text(encoding="utf-8"))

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

    def test_antigravity_command_runs_from_agents_dir(self):
        """Antigravity 执行 hook 时 cwd 是 hooks.json 所在目录（.agents/），验证生成的命令可直接运行。"""
        hooks = json.loads((self.root / ".agents" / "hooks.json").read_text(encoding="utf-8"))
        cmd = hooks["agent-docs"]["SessionStart"][0]["command"]
        r = subprocess.run(cmd, cwd=self.root / ".agents", input="{}", shell=True,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV)
        self.assertEqual(r.returncode, 0, f"{cmd} 失败：\n{r.stdout}\n{r.stderr}")
        ctx = json.loads(r.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("项目当前状态", ctx)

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
        s["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": 'python "$CLAUDE_PROJECT_DIR/.agents/agentdocs/agentdocs.py" hook-stop'}]},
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
        cmds = [h["command"] for g in json.loads(sp.read_text(encoding="utf-8"))["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(sum("agentdocs" in c for c in cmds), 1)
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


class Skill(unittest.TestCase):
    """技能包：自包含、可装到任意 harness 的技能目录、装好的那份能独立 init。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentdocs-skill-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {**ENV, "HOME": str(self.home), "USERPROFILE": str(self.home)}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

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
        self.assertTrue(link.is_symlink() or (hasattr(link, "is_junction") and link.is_junction()))
        self.assertTrue((lib / "scripts" / "agentdocs.py").exists())
        version = re.search(r'^VERSION = "([^"]+)"', TOOL.read_text(encoding="utf-8"), re.M).group(1)
        self.assertEqual(self.run_tool(lib / "scripts" / "agentdocs.py", "version").stdout.strip(), version)


if __name__ == "__main__":
    unittest.main()
