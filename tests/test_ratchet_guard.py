import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
RATCHET = ROOT / ".claude" / "hooks" / "ratchet_guard.py"


def run_ratchet(*args, cwd=None, env=None):
    merged_env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(RATCHET), *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=15,
    )


def git_init_commit(repo: Path):
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", "commit", "-qm", "init"], cwd=repo, env=env, check=True)


class RatchetGuardTest(unittest.TestCase):
    def test_init_creates_starter_files_without_overwriting(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            r = run_ratchet("init", d)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            cfg = t / ".guard" / "ratchet.json"
            readme = t / "tests" / "invariants" / "README.md"
            self.assertTrue(cfg.is_file())
            self.assertTrue(readme.is_file())
            cfg.write_text('{"version": 1, "rules": [{"id": "keep"}]}\n', encoding="utf-8")
            r2 = run_ratchet("init", d)
            self.assertEqual(r2.returncode, 0)
            self.assertIn("keep", cfg.read_text(encoding="utf-8"))

    def test_check_enforces_monotonic_baseline_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "src").mkdir()
            (t / "tests").mkdir()
            (t / "src" / "legacy.py").write_text(
                "# legacy_write in comment should be ignored\n"
                "legacy_write('a')\n"
                "legacy_write('b')\n",
                encoding="utf-8",
            )
            (t / "tests" / "test_legacy.py").write_text("legacy_write('ok_in_test')\n", encoding="utf-8")
            (t / ".guard").mkdir()
            (t / ".guard" / "ratchet.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "no-new-legacy-write",
                                "pattern": r"\blegacy_write\b",
                                "include": ["src/**/*.py"],
                                "exclude": ["**/tests/**"],
                                "ignore_comments": True,
                                "baseline": {"src/legacy.py": 2},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            ok = run_ratchet("check", "--root", d)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

            # Adding a new file using legacy_write fails.
            (t / "src" / "new_caller.py").write_text("legacy_write('bad')\n", encoding="utf-8")
            fail = run_ratchet("check", "--root", d)
            self.assertEqual(fail.returncode, 1)
            self.assertIn("src/new_caller.py", fail.stderr)

    def test_shrink_only_lowers_and_drops_zero_entries(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "src").mkdir()
            (t / "src" / "a.py").write_text("legacy_write('one')\n", encoding="utf-8")
            (t / "src" / "b.py").write_text("clean()\n", encoding="utf-8")
            (t / "src" / "c.py").write_text("legacy_write('1')\nlegacy_write('2')\n", encoding="utf-8")
            (t / ".guard").mkdir()
            cfg = t / ".guard" / "ratchet.json"
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "legacy",
                                "pattern": r"\blegacy_write\b",
                                "include": ["src/**/*.py"],
                                "baseline": {"src/a.py": 3, "src/b.py": 1, "src/c.py": 1},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            r = run_ratchet("shrink", "--root", d, "--write")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            updated = json.loads(cfg.read_text(encoding="utf-8"))
            base = updated["rules"][0]["baseline"]
            # a.py shrank 3 -> 1; b.py shrank 1 -> 0 (dropped); c.py stayed 1 (NEVER raised to 2!).
            self.assertEqual(base, {"src/a.py": 1, "src/c.py": 1})

    def test_git_anti_tamper_blocks_baseline_expansion_and_rule_deletion(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "src").mkdir()
            (t / ".guard").mkdir()
            (t / "src" / "a.py").write_text("legacy_write()\n", encoding="utf-8")
            cfg = t / ".guard" / "ratchet.json"
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "legacy",
                                "pattern": r"\blegacy_write\b",
                                "include": ["src/**/*.py"],
                                "baseline": {"src/a.py": 1},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            git_init_commit(t)

            # Expanding baseline to hide a new violation is blocked by anti-tamper.
            (t / "src" / "a.py").write_text("legacy_write()\nlegacy_write()\n", encoding="utf-8")
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "legacy",
                                "pattern": r"\blegacy_write\b",
                                "include": ["src/**/*.py"],
                                "baseline": {"src/a.py": 2},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            blocked = run_ratchet("check", "--root", d)
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("防篡改", blocked.stderr)

            # Explicit override allows approved baseline update.
            allowed = run_ratchet("check", "--root", d, env={"ALLOW_GUARD_CHANGE": "1"})
            self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)

            # Deleting a rule is also blocked.
            cfg.write_text(json.dumps({"version": 1, "rules": []}), encoding="utf-8")
            deleted = run_ratchet("check", "--root", d)
            self.assertEqual(deleted.returncode, 1)
            self.assertIn("被私自删除", deleted.stderr)

    def test_invariants_and_external_baseline_anti_tamper_vs_base_ref(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "tests" / "invariants").mkdir(parents=True)
            inv = t / "tests" / "invariants" / "test_arch.py"
            inv.write_text("def test_ok():\n    assert 1 == 1\n    assert 2 == 2\n", encoding="utf-8")
            dep_base = t / "dependency-cruiser-baseline.json"
            dep_base.write_text(
                json.dumps([{"from": "lib/a.ts", "to": "app/b.tsx", "rule": {"name": "no-lib-to-app"}}]),
                encoding="utf-8",
            )
            git_init_commit(t)

            # --allow-missing-config still passes when nothing was weakened.
            ok = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

            # Weakening assertion count in tests/invariants/ is blocked.
            inv.write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
            weak = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(weak.returncode, 1)
            self.assertIn("断言数被削减", weak.stderr)

            # Adding pytest.mark.skip inside tests/invariants/ is blocked.
            inv.write_text(
                "import pytest\n@pytest.mark.skip(reason='later')\n"
                "def test_ok():\n    assert 1 == 1\n    assert 2 == 2\n",
                encoding="utf-8",
            )
            skipped = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(skipped.returncode, 1)
            self.assertIn("禁止新增跳过标记", skipped.stderr)

            # Deleting an invariant file is blocked.
            inv.unlink()
            removed = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(removed.returncode, 1)
            self.assertIn("禁止私自删除受保护文件", removed.stderr)

            # Restore inv and test external *baseline*.json monotonic protection.
            inv.write_text("def test_ok():\n    assert 1 == 1\n    assert 2 == 2\n", encoding="utf-8")
            dep_base.write_text(
                json.dumps([
                    {"from": "lib/a.ts", "to": "app/b.tsx", "rule": {"name": "no-lib-to-app"}},
                    {"from": "lib/c.ts", "to": "app/d.tsx", "rule": {"name": "no-lib-to-app"}},
                ]),
                encoding="utf-8",
            )
            expanded = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(expanded.returncode, 1)
            self.assertIn("基线防篡改", expanded.stderr)

            # Shrinking the external baseline is always allowed.
            dep_base.write_text("[]\n", encoding="utf-8")
            shrank = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(shrank.returncode, 0, shrank.stdout + shrank.stderr)

    def test_block_escape_hatches_diff_allows_strings_and_guard_allow(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "src").mkdir()
            pyf = t / "src" / "app.py"
            tsf = t / "src" / "view.ts"
            pyf.write_text("x = 1\n", encoding="utf-8")
            tsf.write_text("export const v: number = 1;\n", encoding="utf-8")
            git_init_commit(t)

            # String literal containing escape text must NOT false-positive.
            pyf.write_text('x = 1\ndoc = "example # noqa: F401"\n', encoding="utf-8")
            tsf.write_text('export const v = "as any";\n', encoding="utf-8")
            ok_str = run_ratchet("check", "--root", d, "--allow-missing-config", "--block-escape-hatches", "--base", "HEAD")
            self.assertEqual(ok_str.returncode, 0, ok_str.stdout + ok_str.stderr)

            # Real Python comment escape hatch and TS `as any` are blocked.
            pyf.write_text("x = 1\ny = 2  # noqa: F401\n", encoding="utf-8")
            tsf.write_text("export const v = (1 as any);\n", encoding="utf-8")
            blocked = run_ratchet("check", "--root", d, "--allow-missing-config", "--block-escape-hatches", "--base", "HEAD")
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("src/app.py", blocked.stderr)
            self.assertIn("src/view.ts", blocked.stderr)

            # Explicit guard-allow justification is permitted.
            pyf.write_text("x = 1\ny = 2  # noqa: F401 guard-allow: third-party stub\n", encoding="utf-8")
            tsf.write_text("export const v = (1 as any); // guard-allow: legacy interop\n", encoding="utf-8")
            justified = run_ratchet("check", "--root", d, "--allow-missing-config", "--block-escape-hatches", "--base", "HEAD")
            self.assertEqual(justified.returncode, 0, justified.stdout + justified.stderr)

    def test_stop_reminder_silent_without_config_and_reports_violation_when_present(self):
        sys.path.insert(0, str(ROOT / ".claude" / "hooks"))
        try:
            import ratchet_guard

            with tempfile.TemporaryDirectory() as d:
                t = Path(d)
                self.assertIsNone(ratchet_guard.reminder(t, t))
                (t / ".guard").mkdir()
                (t / "a.py").write_text("bad_call()\n", encoding="utf-8")
                (t / ".guard" / "ratchet.json").write_text(
                    json.dumps(
                        {
                            "version": 1,
                            "rules": [
                                {
                                    "id": "no-bad",
                                    "pattern": r"\bbad_call\b",
                                    "include": ["**/*.py"],
                                    "baseline": {},
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                msg = ratchet_guard.reminder(t, t)
                self.assertIsNotNone(msg)
                self.assertIn("棘轮门禁未通过", msg)
                self.assertIn("a.py", msg)
        finally:
            sys.path.remove(str(ROOT / ".claude" / "hooks"))


if __name__ == "__main__":
    unittest.main()
