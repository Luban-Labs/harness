import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "init.py"


def run(*args):
    return subprocess.run([sys.executable, str(INIT), *args], capture_output=True, text=True)


class InitProjectTest(unittest.TestCase):
    def test_fresh_dir_gets_all_pieces(self):
        with tempfile.TemporaryDirectory() as d:
            r = run(d)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            t = Path(d)
            self.assertTrue((t / "AGENTS.md").is_file())
            self.assertEqual(os.readlink(t / "CLAUDE.md"), "AGENTS.md")
            self.assertTrue((t / "docs" / "rules" / "harness.md").is_file())
            architecture = (t / "docs" / "rules" / "architecture.md").read_text(encoding="utf-8")
            template = (ROOT / "templates" / "architecture.md").read_text(encoding="utf-8")
            self.assertEqual(architecture, template.split("<!-- 空总图到此为止 -->", 1)[0].rstrip() + "\n")
            self.assertIn("| docs/rules/architecture.md |", (t / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertFalse((t / "docs" / "decisions.md").exists())
            self.assertTrue((t / ".scratch" / ".gitkeep").is_file())
            self.assertTrue((t / ".claude" / "hooks" / "stop_guard.py").is_file())
            self.assertTrue((t / ".codex" / "hooks").is_symlink())
            self.assertTrue((t / ".codex" / "hooks" / "session_start.py").is_file())
            for name in ("session_start.py", "stop_guard.py", "stop_evidence.py",
                         "judgment_twins.py", "doc_sync.py", "judgments.py", "ratchet_guard.py"):
                self.assertEqual((t / ".claude" / "hooks" / name).read_bytes(),
                                 (ROOT / ".claude" / "hooks" / name).read_bytes())
                self.assertEqual((t / ".codex" / "hooks" / name).read_bytes(),
                                 (ROOT / ".claude" / "hooks" / name).read_bytes())
            sources = [path for path in (ROOT / "vendor/matt").iterdir() if path.is_dir()]
            self.assertEqual(len(sources), 8)
            agents = t / ".agents/skills"
            self.assertEqual({p.name for p in agents.iterdir()}, {p.name for p in sources})
            for source in sources:
                link = t / ".claude/skills" / source.name
                self.assertEqual(os.readlink(link), f"../../.agents/skills/{source.name}")
                installed = agents / source.name
                self.assertEqual({p.relative_to(installed): p.read_bytes() for p in installed.rglob("*") if p.is_file()},
                                 {p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()})
            for cfg, prefix in ((t / ".claude" / "settings.json", '"$CLAUDE_PROJECT_DIR"/.claude/hooks'),
                                (t / ".codex" / "hooks.json", ".codex/hooks")):
                data = json.loads(cfg.read_text())
                cmds = [h["command"] for ev in ("SessionStart", "Stop")
                        for g in data["hooks"][ev] for h in g["hooks"]]
                self.assertEqual(len(cmds), 2)
                self.assertTrue(all(prefix in c for c in cmds), cmds)
            self.assertIn(".scratch/.session", (t / ".gitignore").read_text())
            self.assertIn("/hooks", r.stdout)
            self.assertIn("在项目里手敲 /setup-matt-pocock-skills,issue tracker 选本地 markdown", r.stdout)

    def test_no_skill_omits_the_copies_links_and_setup_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            result = run(d, "--no-skill")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((Path(d) / ".agents/skills").exists())
            self.assertFalse((Path(d) / ".claude/skills").exists())
            self.assertNotIn("/setup-matt-pocock-skills", result.stdout)

    def test_with_ratchet_scaffolds_guard_and_invariants_idempotently(self):
        with tempfile.TemporaryDirectory() as d:
            result = run(d, "--no-skill", "--with-ratchet")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            t = Path(d)
            cfg = t / ".guard" / "ratchet.json"
            readme = t / "tests" / "invariants" / "README.md"
            workflow = t / ".github" / "workflows" / "guardrails.yml"
            self.assertTrue(cfg.is_file())
            self.assertTrue(readme.is_file())
            self.assertTrue(workflow.is_file())
            self.assertEqual(json.loads(cfg.read_text(encoding="utf-8")), {"version": 1, "rules": []})
            cfg.write_text('{"version": 1, "rules": [{"id": "custom"}]}\n', encoding="utf-8")
            workflow.write_text("name: Custom\n", encoding="utf-8")
            again = run(d, "--no-skill", "--with-ratchet")
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertIn("custom", cfg.read_text(encoding="utf-8"))
            self.assertEqual(workflow.read_text(encoding="utf-8"), "name: Custom\n")

    def test_with_ci_and_optional_stack_templates_scaffold_idempotently(self):
        with tempfile.TemporaryDirectory() as d:
            result = run(d, "--no-skill", "--with-ci", "--with-ast-grep", "--with-tach", "--with-depcruise")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            t = Path(d)
            for rel in (
                ".github/workflows/guardrails.yml",
                "sgconfig.yml",
                "rules/no-bare-except.yml",
                "tach.toml",
                ".dependency-cruiser.cjs",
            ):
                self.assertTrue((t / rel).is_file(), f"missing {rel}")
            self.assertFalse((t / ".guard" / "ratchet.json").exists())
            (t / "tach.toml").write_text("# customized\n", encoding="utf-8")
            again = run(d, "--no-skill", "--with-tach")
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertEqual((t / "tach.toml").read_text(encoding="utf-8"), "# customized\n")

    def test_unknown_flag_fails_without_writing_files(self):
        with tempfile.TemporaryDirectory() as d:
            result = run(d, "--no-skill", "--with-typo")
            self.assertEqual(result.returncode, 1)
            self.assertIn("未知选项", result.stderr)
            self.assertFalse((Path(d) / "AGENTS.md").exists())

    def test_rerun_is_idempotent_and_keeps_edited_agents_md(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run(d).returncode, 0)
            t = Path(d)
            (t / "AGENTS.md").write_text("# 我的规则\n")
            (t / "docs/rules/architecture.md").write_text("# 我的总图\n\n业务链\n", encoding="utf-8")
            before = {p: p.stat().st_mtime_ns for p in t.rglob("*") if p.is_file()}
            r = run(d)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertEqual((t / "AGENTS.md").read_text(), "# 我的规则\n")
            self.assertEqual((t / "docs/rules/architecture.md").read_text(encoding="utf-8"),
                             "# 我的总图\n\n业务链\n")
            after = {p: p.stat().st_mtime_ns for p in t.rglob("*") if p.is_file()}
            changed = [p for p in before if before[p] != after.get(p)]
            self.assertEqual(changed, [], changed)
            self.assertIn("路由表里要有一行", r.stdout)
            self.assertIn("「改动的影响面」", r.stdout)
            self.assertIn("设计前梳理整体 → docs/rules/architecture.md", r.stdout)

    def test_existing_agents_notice_includes_the_templates_fixed_routes(self):
        with tempfile.TemporaryDirectory() as d:
            agents = Path(d) / "AGENTS.md"
            agents.write_bytes(b"# Owner rules\n")
            result = run(d)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            template = (ROOT / "templates/AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("docs/rules/harness.md「长期文档」", result.stdout)
            for row in template.splitlines():
                if row.startswith("| ") and "docs/rules/" in row:
                    cells = [part.strip() for part in row.strip("|").split("|")]
                    self.assertIn(" → ".join(cells), result.stdout)
            self.assertNotIn("[示例：", result.stdout)
            self.assertEqual(agents.read_bytes(), b"# Owner rules\n")

    def test_conflict_refuses_before_writing_anything(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / ".claude" / "hooks").mkdir(parents=True)
            (t / ".claude" / "hooks" / "stop_guard.py").write_text("print('mine')\n")
            r = run(d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("冲突", r.stdout)
            self.assertIn("stop_guard.py", r.stdout)
            self.assertFalse((t / "AGENTS.md").exists())
            self.assertFalse((t / ".scratch").exists())
            self.assertFalse((t / ".codex").exists())

    def test_wrong_symlink_target_is_a_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "AGENTS.md").write_text("x")
            (t / "CLAUDE.md").symlink_to("README.md")
            r = run(d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("CLAUDE.md", r.stdout)
            self.assertFalse((t / "docs").exists())

    def test_merges_into_existing_settings_without_dropping_keys(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / ".claude" / "settings.json"
            cfg.parent.mkdir()
            cfg.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]},
                                       "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}))
            self.assertEqual(run(d).returncode, 0)
            data = json.loads(cfg.read_text())
            self.assertEqual(data["permissions"], {"allow": ["Bash(ls:*)"]})
            stop_cmds = [h["command"] for g in data["hooks"]["Stop"] for h in g["hooks"]]
            self.assertEqual(stop_cmds[0], "echo hi")
            self.assertEqual(len(stop_cmds), 2)
            self.assertEqual(run(d).returncode, 0)
            self.assertEqual(len([h for g in json.loads(cfg.read_text())["hooks"]["Stop"] for h in g["hooks"]]), 2)

    def test_bad_json_config_is_a_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / ".codex" / "hooks.json"
            cfg.parent.mkdir()
            cfg.write_text("{not json")
            r = run(d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("hooks.json", r.stdout)
            self.assertFalse((Path(d) / "AGENTS.md").exists())


class MattUpdateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.harness = self.root / "harness"
        self.vendor = self.harness / "vendor/matt"
        shutil.copytree(ROOT / "vendor/matt", self.vendor)
        shutil.copy2(INIT, self.harness / "init.py")
        (self.harness / "dsh").mkdir()
        shutil.copy2(ROOT / "dsh/cc_hooks.py", self.harness / "dsh/cc_hooks.py")
        (self.vendor / "unrelated").write_bytes(b"keep")
        self.upstream = self.root / "upstream"
        self.upstream.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_COUNT": "1", "PYTHONDONTWRITEBYTECODE": "1",
                    "GIT_CONFIG_VALUE_0": "https://github.com/mattpocock/skills"}

    def snapshot(self):
        return {path.relative_to(self.vendor): path.read_bytes() for path in self.vendor.rglob("*") if path.is_file()}

    def update(self, origin):
        env = dict(self.env, GIT_CONFIG_KEY_0=f"url.{origin.as_uri()}.insteadOf")
        return subprocess.run([sys.executable, "init.py", "--update-matt"], cwd=self.harness,
                              env=env, text=True, capture_output=True, timeout=20)

    def test_shallow_update_replaces_only_the_selected_vendor_content_and_source(self):
        env = {**self.env, "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "Test",
               "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

        def git(*args):
            return subprocess.check_output(["git", "-c", f"core.hooksPath={os.devnull}", *args],
                                           cwd=self.upstream, env=env, text=True, timeout=10).strip()

        git("init", "-q")
        for source in self.vendor.iterdir():
            if source.is_dir():
                skill = self.upstream / "skills/engineering" / source.name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(f"upstream {source.name}\n", encoding="utf-8")
        extra = self.upstream / "skills/other-skill"
        extra.mkdir()
        (extra / "SKILL.md").write_bytes(b"extra")
        (self.upstream / "LICENSE").write_bytes(b"new license")
        git("add", ".")
        git("commit", "-qm", "new version")
        expected = git("rev-parse", "HEAD")

        result = self.update(self.upstream)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn(expected, result.stdout)
        self.assertEqual((self.vendor / "SOURCE").read_text().splitlines(),
                         ["https://github.com/mattpocock/skills", expected])
        self.assertEqual((self.vendor / "LICENSE").read_bytes(), b"new license")
        self.assertEqual((self.vendor / "unrelated").read_bytes(), b"keep")
        self.assertFalse((self.vendor / "other-skill").exists())
        for source in self.vendor.iterdir():
            if source.is_dir():
                self.assertEqual(sorted(p.name for p in source.iterdir()), ["SKILL.md"])
                self.assertEqual((source / "SKILL.md").read_text(), f"upstream {source.name}\n")

    def test_failed_clone_keeps_original_vendor_bytes(self):
        before = self.snapshot()
        result = self.update(self.root / "missing-upstream")
        self.assertEqual(result.returncode, 1)
        self.assertIn("更新 matt skill 失败", result.stderr)
        self.assertEqual(self.snapshot(), before)


class CodexTrustHashTest(unittest.TestCase):
    def test_reproduces_known_codex_trust_hash(self):
        # 对照向量:owner 机器上 Codex /hooks 为 {"type":"command","command":<cmd>,"timeout":5} 写下的 trusted_hash
        sys.path.insert(0, str(ROOT))
        import init
        with tempfile.TemporaryDirectory() as d:
            hj = Path(d) / "hooks.json"
            hj.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
                {"type": "command", "command": "/Users/sangba/.codeisland/codeisland-bridge --source codex", "timeout": 5}]}]}}))
            entries = init.codex_trust_entries(hj)
            self.assertEqual(entries[0][0], f"{hj}:session_start:0:0")
            self.assertEqual(entries[0][1], "sha256:a8afc32db558e2dbc9583c320392ce307f02e9c3d4b987b5021fd59d645d94bf")

    def test_init_prints_trust_entries(self):
        with tempfile.TemporaryDirectory() as d:
            r = run(d)
            self.assertEqual(r.returncode, 0)
            self.assertIn("hooks.state", r.stdout)
            self.assertEqual(r.stdout.count("trusted_hash"), 2)


if __name__ == "__main__":
    unittest.main()

