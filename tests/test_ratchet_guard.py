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
    for var in ("GITHUB_HEAD_REF", "GITHUB_REF", "GITHUB_REF_NAME", "ALLOW_GUARD_CHANGE"):
        merged_env.pop(var, None)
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

    def test_code_lines_ratchet_ignores_comments_shrinks_and_blocks_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "src").mkdir()
            (t / ".guard").mkdir()
            # 3 code lines + blank + comments (both Python and TS block comments)
            (t / "src" / "hot.py").write_text(
                "# header comment\n\na = 1\nb = 2  # trailing\nc = 3\n",
                encoding="utf-8",
            )
            (t / "src" / "view.ts").write_text(
                "/*\n * multi-line\n * block comment\n */\n// single\nexport const x = 1;\nexport const y = 2;\n",
                encoding="utf-8",
            )
            cfg = t / ".guard" / "ratchet.json"
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "hot-code-lines",
                                "kind": "code_lines",
                                "include": ["src/**/*.py", "src/**/*.ts"],
                                "max_lines": 2,
                                "ignore_comments": True,
                                "baseline": {"src/hot.py": 3},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            git_init_commit(t)

            # Passes: hot.py has 3 <= baseline 3; view.ts has 2 <= max_lines 2 (comments ignored).
            ok = run_ratchet("check", "--root", d)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertNotIn("view.ts", ok.stdout)

            # Adding more comments to view.ts still passes (comments aren't counted).
            (t / "src" / "view.ts").write_text(
                "/* block */\n// c1\n// c2\nexport const x = 1;\nexport const y = 2;\n",
                encoding="utf-8",
            )
            self.assertEqual(run_ratchet("check", "--root", d).returncode, 0)

            # Adding 1 real code line to view.ts fails (> max_lines 2).
            (t / "src" / "view.ts").write_text(
                "export const x = 1;\nexport const y = 2;\nexport const z = 3;\n",
                encoding="utf-8",
            )
            fail = run_ratchet("check", "--root", d)
            self.assertEqual(fail.returncode, 1)
            self.assertIn("有效代码 3 行 > 上限 2 行", fail.stderr)

            # Raising max_lines or adding view.ts to baseline is blocked by anti-tamper.
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "hot-code-lines",
                                "kind": "code_lines",
                                "include": ["src/**/*.py", "src/**/*.ts"],
                                "max_lines": 3,
                                "baseline": {"src/hot.py": 3},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            tamper = run_ratchet("check", "--root", d)
            self.assertEqual(tamper.returncode, 1)
            self.assertIn("max_lines 被扩大", tamper.stderr)

            # Restore config & view.ts, shrink hot.py down to 2 (<= max_lines) -> dropped from baseline.
            subprocess.run(["git", "checkout", "--", ".guard/ratchet.json", "src/view.ts"], cwd=t, check=True)
            (t / "src" / "hot.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
            sh = run_ratchet("shrink", "--root", d, "--write")
            self.assertEqual(sh.returncode, 0, sh.stdout + sh.stderr)
            updated = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(updated["rules"][0]["baseline"], {})

            # Regression: JS/TS template string holding `/*` must NOT swallow following code,
            # and trailing `a(); /* ... */` block comment must NOT inflate effective line count.
            (t / "src" / "tpl.ts").write_text(
                "const s = `\n/*\n`;\nforbidden();\n",
                encoding="utf-8",
            )
            (t / "src" / "trailing.ts").write_text(
                "a(); /*\ncomment body\n*/\nb();\n",
                encoding="utf-8",
            )
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "no-forbidden",
                                "pattern": r"\bforbidden\b",
                                "include": ["src/tpl.ts"],
                                "baseline": {},
                            },
                            {
                                "id": "trailing-lines",
                                "kind": "code_lines",
                                "include": ["src/trailing.ts"],
                                "max_lines": 2,
                                "baseline": {},
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            r_tpl = run_ratchet("check", "--root", d, env={"ALLOW_GUARD_CHANGE": "1"})
            self.assertEqual(r_tpl.returncode, 1)
            self.assertIn("src/tpl.ts", r_tpl.stderr)
            self.assertNotIn("src/trailing.ts", r_tpl.stderr)

            # Regression: stale baseline <= max_lines must neither cap normal files below max_lines nor skip shrink write.
            (t / "src" / "trailing.ts").write_text("a();\nb();\n", encoding="utf-8")
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "trailing-lines",
                                "kind": "code_lines",
                                "include": ["src/trailing.ts"],
                                "max_lines": 5,
                                "baseline": {"src/trailing.ts": 2},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (t / "src" / "trailing.ts").write_text("a();\nb();\nc();\n", encoding="utf-8")
            self.assertEqual(run_ratchet("check", "--root", d, env={"ALLOW_GUARD_CHANGE": "1"}).returncode, 0)
            (t / "src" / "trailing.ts").write_text("a();\nb();\n", encoding="utf-8")
            sh_stale = run_ratchet("shrink", "--root", d, "--write")
            self.assertEqual(sh_stale.returncode, 0, sh_stale.stdout + sh_stale.stderr)
            self.assertEqual(json.loads(cfg.read_text(encoding="utf-8"))["rules"][0]["baseline"], {})

            # Regression: adding exclude=["**/*"] to disable an existing rule is blocked by anti-tamper.
            git_init_commit(t)
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "id": "trailing-lines",
                                "kind": "code_lines",
                                "include": ["src/trailing.ts"],
                                "exclude": ["**/*"],
                                "max_lines": 5,
                                "baseline": {},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            exc_tamper = run_ratchet("check", "--root", d)
            self.assertEqual(exc_tamper.returncode, 1)
            self.assertIn("新增了 exclude 豁免", exc_tamper.stderr)

    def test_protected_paths_blocks_redline_on_agent_branch_and_hardens_bypasses(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / ".github" / "workflows").mkdir(parents=True)
            (t / "src").mkdir()
            (t / ".guard").mkdir()
            (t / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (t / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            cfg = t / ".guard" / "ratchet.json"
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "protected_paths": [
                            {
                                "id": "agent-infra-redline",
                                "branches": ["feat/agent-*"],
                                "paths": [".github/**", ".guard/ratchet.json"],
                                "reason": "自维护分支禁改基建",
                            }
                        ],
                        "rules": [],
                    }
                ),
                encoding="utf-8",
            )
            git_init_commit(t)
            git_env = {
                **os.environ,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
            }
            subprocess.run(["git", "branch", "-M", "main"], cwd=t, env=git_env, check=True)

            # Editing .github/workflows/ci.yml on main is allowed.
            (t / ".github" / "workflows" / "ci.yml").write_text("name: CI v2\n", encoding="utf-8")
            on_main = run_ratchet("check", "--root", d)
            self.assertEqual(on_main.returncode, 0, on_main.stdout + on_main.stderr)
            subprocess.run(["git", "checkout", "--", ".github/workflows/ci.yml"], cwd=t, env=git_env, check=True)

            # Switch to feat/agent-42: editing src/app.py is allowed.
            subprocess.run(["git", "switch", "-qc", "feat/agent-42"], cwd=t, env=git_env, check=True)
            (t / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
            self.assertEqual(run_ratchet("check", "--root", d).returncode, 0)

            # Regression #10: main moving ahead on .github/workflows/ci.yml must NOT trigger false positive on branch.
            subprocess.run(["git", "switch", "-q", "main"], cwd=t, env=git_env, check=True)
            (t / ".github" / "workflows" / "ci.yml").write_text("name: CI updated on main\n", encoding="utf-8")
            subprocess.run(["git", "add", ".github/workflows/ci.yml"], cwd=t, env=git_env, check=True)
            subprocess.run(
                ["git", "-c", f"core.hooksPath={os.devnull}", "commit", "-qm", "chore: main ci update"],
                cwd=t,
                env=git_env,
                check=True,
            )
            subprocess.run(["git", "switch", "-q", "feat/agent-42"], cwd=t, env=git_env, check=True)
            ok_main_ahead = run_ratchet("check", "--root", d, "--base", "main")
            self.assertEqual(ok_main_ahead.returncode, 0, ok_main_ahead.stdout + ok_main_ahead.stderr)

            # Regression #7: staged edit to .github/workflows/ci.yml masked by restoring worktree is still blocked!
            ci_file = t / ".github" / "workflows" / "ci.yml"
            orig_ci = ci_file.read_text(encoding="utf-8")
            ci_file.write_text("name: CI staged hack\n", encoding="utf-8")
            subprocess.run(["git", "add", ".github/workflows/ci.yml"], cwd=t, env=git_env, check=True)
            ci_file.write_text(orig_ci, encoding="utf-8")
            blocked_staged = run_ratchet("check", "--root", d)
            self.assertEqual(blocked_staged.returncode, 1)
            self.assertIn("分支红线拦截", blocked_staged.stderr)
            subprocess.run(["git", "reset", "-q", "HEAD", "--", ".github/workflows/ci.yml"], cwd=t, env=git_env, check=True)

            # Regression #3: no --branch CLI override escape hatch exists.
            no_branch_flag = run_ratchet("check", "--root", d, "--branch", "main")
            self.assertNotEqual(no_branch_flag.returncode, 0)

            # Regression #8: nonexistent explicit --base fails closed instead of silently skipping.
            bad_base = run_ratchet("check", "--root", d, "--base", "nonexistent-ref-xyz")
            self.assertEqual(bad_base.returncode, 1)
            self.assertIn("无法解析基准提交", bad_base.stderr)

            # Regression #1: deleting .guard/ratchet.json with --allow-missing-config is blocked AND still enforces redlines.
            cfg.unlink()
            ci_file.write_text("name: CI hacked after config delete\n", encoding="utf-8")
            del_cfg = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "main")
            self.assertEqual(del_cfg.returncode, 1)
            self.assertIn("受保护配置文件 `.guard/ratchet.json` 被私自删除", del_cfg.stderr)
            self.assertIn("分支红线拦截", del_cfg.stderr)
            subprocess.run(["git", "checkout", "--", ".guard/ratchet.json", ".github/workflows/ci.yml"], cwd=t, env=git_env, check=True)

            # Regression #2: committing tampered config (removing protected_paths) on branch is still caught by default check!
            cfg.write_text(json.dumps({"version": 1, "rules": []}), encoding="utf-8")
            subprocess.run(["git", "add", ".guard/ratchet.json"], cwd=t, env=git_env, check=True)
            subprocess.run(
                ["git", "-c", f"core.hooksPath={os.devnull}", "commit", "-qm", "chore: drop redline"],
                cwd=t,
                env=git_env,
                check=True,
            )
            committed_tamper = run_ratchet("check", "--root", d)
            self.assertEqual(committed_tamper.returncode, 1)
            self.assertIn("红线规则 `agent-infra-redline` 被私自删除", committed_tamper.stderr)

            # Regression #6: anonymous protected_paths rule without `id` is rejected even with ALLOW_GUARD_CHANGE=1.
            cfg.write_text(
                json.dumps({"version": 1, "protected_paths": [{"branches": ["feat/*"], "paths": [".github/**"]}], "rules": []}),
                encoding="utf-8",
            )
            anon_err = run_ratchet("check", "--root", d, env={"ALLOW_GUARD_CHANGE": "1"})
            self.assertEqual(anon_err.returncode, 1)
            self.assertIn("缺少非空字符串 id", anon_err.stderr)
            anon_real = run_ratchet("check", "--root", d)
            self.assertEqual(anon_real.returncode, 1)
            self.assertIn("缺少非空字符串 id", anon_real.stderr)

    def test_hardening_redline_not_bypassed_by_allow_guard_change_and_slash_branch(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "windows").mkdir()
            (t / ".guard").mkdir()
            (t / "windows" / "run.ps1").write_text("Write-Host ok\n", encoding="utf-8")
            cfg = t / ".guard" / "ratchet.json"
            cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "protected_paths": [
                            {
                                "id": "agent-redline",
                                "branches": ["feat/agent-**"],
                                "paths": ["windows/**"],
                                "reason": "禁改 Windows 运维脚本",
                            }
                        ],
                        "rules": [],
                    }
                ),
                encoding="utf-8",
            )
            git_init_commit(t)
            git_env = {
                **os.environ,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
            }
            subprocess.run(["git", "branch", "-M", "main"], cwd=t, env=git_env, check=True)
            subprocess.run(["git", "switch", "-qc", "feat/agent-123/fix"], cwd=t, env=git_env, check=True)
            (t / "windows" / "run.ps1").write_text("Write-Host hacked\n", encoding="utf-8")

            # Slash branch name feat/agent-123/fix is matched AND ALLOW_GUARD_CHANGE=1 cannot bypass redline.
            res = run_ratchet("check", "--root", d, env={"ALLOW_GUARD_CHANGE": "1"})
            self.assertEqual(res.returncode, 1)
            self.assertIn("分支红线拦截", res.stderr)

    def test_invariants_blocks_semantic_assertion_replacement_and_trivial_tautology(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            (t / "tests" / "invariants").mkdir(parents=True)
            inv = t / "tests" / "invariants" / "test_guard.py"
            inv.write_text("def test_rule():\n    errors = []\n    assert not errors\n", encoding="utf-8")
            git_init_commit(t)

            # Replacing `assert not errors` with `assert True` keeps count=1 but MUST be blocked!
            inv.write_text("def test_rule():\n    errors = []\n    assert True\n", encoding="utf-8")
            res = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(res.returncode, 1)
            self.assertIn("恒真占位断言", res.stderr)
            self.assertIn("修改或削弱了已有断言", res.stderr)

            # Purely adding a new assertion without altering existing ones still passes.
            inv.write_text("def test_rule():\n    errors = []\n    assert not errors\n    assert len(errors) == 0\n", encoding="utf-8")
            ok = run_ratchet("check", "--root", d, "--allow-missing-config", "--base", "HEAD")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_strict_git_failure_fails_closed_and_oversized_file_not_dropped_by_shrink(self):
        sys.path.insert(0, str(ROOT / ".claude" / "hooks"))
        try:
            import ratchet_guard

            with tempfile.TemporaryDirectory() as d:
                t = Path(d)
                (t / "src").mkdir()
                (t / ".guard").mkdir()
                big = t / "src" / "huge.py"
                big.write_text("x = 1\n" * 5, encoding="utf-8")
                cfg = t / ".guard" / "ratchet.json"
                cfg.write_text(
                    json.dumps(
                        {
                            "version": 1,
                            "rules": [
                                {
                                    "id": "lines",
                                    "kind": "code_lines",
                                    "include": ["src/**/*.py"],
                                    "max_lines": 2,
                                    "baseline": {"src/huge.py": 5},
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                git_init_commit(t)

                # Oversized/skipped file must NOT be treated as 0 lines or dropped by shrink!
                orig_limit = ratchet_guard.MAX_FILE_BYTES
                try:
                    ratchet_guard.MAX_FILE_BYTES = 10
                    violations, _ = ratchet_guard.evaluate_config(t, cfg)
                    self.assertTrue(any("扫描不完整" in v for v in violations), violations)
                    changes, updated = ratchet_guard.shrink_config(t, cfg, write=False)
                    self.assertEqual(changes, [])
                    self.assertEqual(updated["rules"][0]["baseline"], {"src/huge.py": 5})
                finally:
                    ratchet_guard.MAX_FILE_BYTES = orig_limit

                # Git failure in strict_git=True fails closed instead of silently returning OK.
                orig_run = ratchet_guard._run_git
                try:
                    ratchet_guard._run_git = lambda *_a, **_kw: None
                    violations = ratchet_guard.check_invariants_tamper(t, "HEAD", strict_git=True)
                    self.assertTrue(any("fail-closed" in v for v in violations), violations)
                finally:
                    ratchet_guard._run_git = orig_run

            # Stop reminder returns None when payload indicates a read-only turn (no edits).
            with tempfile.TemporaryDirectory() as d:
                t = Path(d)
                (t / ".guard").mkdir()
                (t / "a.py").write_text("bad_call()\n", encoding="utf-8")
                (t / ".guard" / "ratchet.json").write_text(
                    json.dumps({"version": 1, "rules": [{"id": "no-bad", "pattern": r"\bbad_call\b", "include": ["**/*.py"], "baseline": {}}]}),
                    encoding="utf-8",
                )
                transcript = t / "session.jsonl"
                transcript.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}) + "\n", encoding="utf-8")
                self.assertIsNone(ratchet_guard.reminder(t, t, payload={"transcript_path": str(transcript)}))
        finally:
            sys.path.remove(str(ROOT / ".claude" / "hooks"))


if __name__ == "__main__":
    unittest.main()
