"""Exercise document checks against real commit history and the public Stop hook."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

from hook_support import HookCase, REPO


HOOKS = REPO / ".claude/hooks"
TABLE = "docs/rules/core-judgments.md"
SESSION = "cb260c48-3465-481c-9e57-cea155732e77"


def card(name, file="src/decision.py", *, checked="", extra=""):
    return (f"## {name}\n- 定义: {name}的定义{extra}\n- 唯一实现: `{file}:decide`\n"
            f"- 语义例外: 无\n- 待收口: 无\n{checked}\n")


class DocSyncTest(HookCase):
    def setUp(self):
        super().setUp()
        self.env = {**os.environ, "HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull, "PYTHONDONTWRITEBYTECODE": "1"}
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.hooksPath", os.devnull)
        self.write(".scratch/active/spec.md", f"Status: in-progress\n会话: {SESSION}\n\n"
                   "## 验收\n- [x] [我] 已验\n\n## 进展\n")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True,
                                       env=self.env, timeout=10).strip()

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit(self, title):
        self.git("add", "-A")
        self.git("commit", "-qm", title)
        return self.git("rev-parse", "HEAD")

    def stop(self, *, cwd=None):
        cwd = cwd or self.root
        output = self.run_stop({"cwd": str(cwd), "session_id": SESSION, "turn_id": "t1"}, cwd=cwd)
        return json.loads(output)["reason"]

    def lint(self):
        return subprocess.run([sys.executable, str(HOOKS / "doc_sync.py"), "lint"],
                              cwd=self.root, env=self.env, text=True, capture_output=True, timeout=20)

    def test_stop_card_history_and_explicit_check(self):
        untouched, revised = card("未更新卡"), card("已经更新卡")
        self.write(TABLE, untouched + revised)
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("add table")
        self.write("src/decision.py", "def decide(): return 2\n")
        code_commit = self.commit("change implementation")
        self.write(TABLE, untouched + card("已经更新卡", extra="已改"))
        self.commit("revise only the second card")
        output = self.stop()
        self.assertIn("收件两问", output)
        self.assertIn("待核卡(共 1 张)", output)
        self.assertIn("未更新卡", output)
        self.assertNotIn("已经更新卡", output)
        self.write(TABLE, card("未更新卡", checked=f"- 核对: `{code_commit[:8]}`")
                   + card("已经更新卡", extra="已改"))
        self.assertNotIn("待核卡", self.stop())

    def test_invalid_checks_force_review_and_still_track_changes_since_the_card_edit(self):
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.git("branch", "side")
        self.git("switch", "-q", "side")
        self.write("side.txt", "squashed history\n")
        side = self.commit("side-only commit")
        self.git("switch", "-q", "-")
        stamps = {"找不到对象": "0" * 40, "分支外对象": side, "手误": "typo"}
        self.write(TABLE, "".join(card(name, checked=f"- 核对: `{stamp}`") for name, stamp in stamps.items()))
        self.commit("review table")
        self.assertIn("待核卡(共 3 张)", self.stop())
        for result in (self.stop(), self.lint().stdout):
            for name in stamps:
                self.assertIn(f"{name}（核对无效）", result)
            self.assertNotIn("← src/decision.py", result)

        self.write("src/decision.py", "def decide(): return 2\n")
        verified = self.commit("change implementation")
        for result in (self.stop(), self.lint().stdout):
            for name in stamps:
                self.assertIn(f"{name}（核对无效） ← src/decision.py", result)

        self.write(TABLE, "".join(card(name, checked=f"- 核对: `{verified[:8]}`") for name in stamps))
        self.assertNotIn("待核卡", self.stop())

    def test_non_utf8_document_is_reported_without_hiding_other_drift(self):
        self.write("docs/good.md", "# Good\n`src/decision.py`\n")
        self.write("docs/bad.md", "# Initially readable\n").write_bytes(b"\xff\xfe")
        self.write(TABLE, "# Initially readable\n").write_bytes(b"\xff\xfe")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change referenced file")
        self.assertIn("docs/good.md「Good」 → src/decision.py", self.stop())
        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn(f"读不了的文档（2）\n  docs/bad.md\n  {TABLE}", result.stdout)
        self.assertIn("docs/good.md「Good」 → src/decision.py", result.stdout)

    def test_read_and_stat_failures_are_isolated_per_document(self):
        self.write("docs/good.md", "# Good\n`src/decision.py`\n")
        failed_read = self.write("docs/failed-read.md", "# Failed read\n")
        failed_stat = self.write("docs/failed-stat.md", "# Failed stat\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change referenced file")
        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            read, stat = doc_sync.read_no_follow, Path.stat

            def read_document(path):
                if path == failed_read:
                    raise PermissionError("failed read")
                return read(path)

            def stat_path(path, *args, **kwargs):
                if path == failed_stat:
                    raise OSError("failed stat")
                return stat(path, *args, **kwargs)

            output = io.StringIO()
            with mock.patch.object(doc_sync, "read_no_follow", side_effect=read_document), \
                 mock.patch.object(Path, "stat", stat_path), redirect_stdout(output):
                doc_sync.lint(self.root)
            self.assertIn("读不了的文档（2）\n  docs/failed-read.md\n  docs/failed-stat.md", output.getvalue())
            self.assertIn("docs/good.md「Good」 → src/decision.py", output.getvalue())
        finally:
            sys.path.remove(str(HOOKS))

    def test_card_table_ignores_symlinked_parent_directories(self):
        self.write("src/decision.py", "def decide(): return 1\n")
        first = self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change implementation")
        text = card("链接后面的卡", checked=f"- 核对: `{first}`")
        outside = self.root.parent / "outside-docs"
        (outside / "rules").mkdir(parents=True)
        (outside / "rules/core-judgments.md").write_text(text, encoding="utf-8")
        docs = self.root / "docs"
        docs.symlink_to(outside, target_is_directory=True)
        self.assertNotIn("链接后面的卡", self.stop())
        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("链接后面的卡", result.stdout)

        docs.unlink()
        docs.mkdir()
        inner = self.root / "inner-rules"
        inner.mkdir()
        (inner / "core-judgments.md").write_text(text, encoding="utf-8")
        (docs / "rules").symlink_to(inner, target_is_directory=True)
        self.assertNotIn("链接后面的卡", self.stop())
        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("链接后面的卡", result.stdout)

    def test_bad_citation_resolutions_keep_other_citations_in_the_same_document(self):
        self.write("docs/design.md", "# Design\n`loop.py` `unreadable.py` `malformed.py` `src/decision.py`\n")
        (self.root / "loop.py").symlink_to("loop.py")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change referenced file")
        self.assertIn("docs/design.md「Design」 → src/decision.py", self.stop())
        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            resolve = Path.resolve
            errors = {"loop.py": RuntimeError, "unreadable.py": OSError, "malformed.py": ValueError}

            def resolve_path(path, *args, **kwargs):
                if path.name in errors:
                    raise errors[path.name](path.name)
                return resolve(path, *args, **kwargs)

            output = io.StringIO()
            with mock.patch.object(Path, "resolve", resolve_path), redirect_stdout(output):
                doc_sync.lint(self.root)
            self.assertIn("docs/design.md「Design」 → src/decision.py", output.getvalue())
        finally:
            sys.path.remove(str(HOOKS))

    def test_partial_citation_cannot_follow_a_tracked_parent_symlink_outside_the_project(self):
        self.write("docs/design.md", "# Design\n`external.py` `src/decision.py`\n")
        external = self.write("lib/sub/external.py", "decision = 1\n")
        self.write("src/decision.py", "decision = 1\n")
        self.commit("initial")
        external.write_text("decision = 2\n", encoding="utf-8")
        self.write("src/decision.py", "decision = 2\n")
        self.commit("change both files")
        outside = self.root.parent / "external"
        external.parent.rename(outside)
        external.parent.symlink_to(outside, target_is_directory=True)
        stop = self.stop()
        self.assertIn("docs/design.md「Design」 → src/decision.py", stop)
        self.assertNotIn("lib/sub/external.py", stop)

    def test_a_card_deletion_is_a_section_change_and_reverted_code_is_ignored(self):
        self.write(TABLE, card("有删减的卡", extra="待删字") + card("无改动的卡"))
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change")
        self.write(TABLE, card("有删减的卡") + card("无改动的卡"))
        self.commit("delete text from first card")
        output = self.stop()
        self.assertIn("无改动的卡", output)
        self.assertNotIn("有删减的卡", output)
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("revert body")
        reverted = self.stop()
        self.assertNotIn("无改动的卡", reverted)
        self.assertIn("有删减的卡", reverted)

    def test_merged_content_change_still_triggers_review(self):
        self.write(TABLE, card("合并判断"))
        self.write("docs/design.md", "# Design\n`src/decision.py`\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.git("switch", "-qc", "side")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("side content change")
        self.git("switch", "-q", "-")
        self.write("other.txt", "main progress\n")
        self.commit("unrelated main commit")
        self.git("merge", "--no-ff", "-qm", "merge side change", "side")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("合并判断", output)
            self.assertIn("docs/design.md「Design」 → src/decision.py", output)

    def test_worktree_uses_its_own_git_history_and_main_task_archive(self):
        self.write(TABLE, card("分支判断"))
        self.write("docs/design.md", "# Design\n`src/decision.py`\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        linked = self.root.parent / "linked"
        self.git("worktree", "add", "-qb", "side", str(linked))
        for i in range(5):
            self.write(f".scratch/archive/{i}/spec.md", "Status: done\n")
        (linked / "src/decision.py").write_text("def decide(): return 2\n", encoding="utf-8")
        self.git("-C", str(linked), "commit", "-qam", "side change")
        self.assertNotIn("分支判断", self.stop())
        output = self.stop(cwd=linked)
        self.assertIn("分支判断", output)
        self.assertIn("docs/design.md「Design」", output)
        self.assertIn("新归档 5 个 Task", output)
        (linked / "src/decision.py").write_text("def decide(): return 1\n", encoding="utf-8")
        self.git("-C", str(linked), "commit", "-qam", "side revert")
        self.git("merge", "--no-ff", "-qm", "merge side history", "side")
        merged = self.stop()
        self.assertNotIn("分支判断", merged)
        self.assertNotIn("docs/design.md", merged)

    def test_document_recheck_and_uncommitted_code_changes(self):
        self.write("docs/design.md", "# Design\n`src/decision.py`\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.assertNotIn("点名了改过文件的文档", self.stop())
        self.commit("change referenced file")
        self.assertIn("点名了改过文件的文档(共 1 条)", self.stop())
        self.write("docs/design.md", "# Design\n`src/decision.py` 已核对\n")
        self.commit("review the document")
        self.assertNotIn("点名了改过文件的文档", self.stop())

    def test_document_check_mutes_drift_until_the_next_cited_code_commit(self):
        documents = {
            "AGENTS.md": ("# Rules\n`src/decision.py`\n", "Rules"),
            "docs/design.md": ("# Design\n\n## Code\n`src/decision.py`\n", "Code"),
        }
        for doc, (text, _) in documents.items():
            self.write(doc, text)
        self.write("src/decision.py", "decision = 1\n")
        self.commit("initial")
        self.write("src/decision.py", "decision = 2\n")
        checked = self.commit("first code change")
        for output in (self.stop(), self.lint().stdout):
            for doc, (_, title) in documents.items():
                self.assertIn(f"{doc}「{title}」 → src/decision.py", output)

        self.write("AGENTS.md", documents["AGENTS.md"][0] + f"\n<!-- 核对: {checked} -->\n")
        self.write("docs/design.md", documents["docs/design.md"][0].replace(
            "## Code\n", f"<!-- 核对: `{checked[:7]}` -->\n\n## Code\n"))
        self.assertNotIn("点名了改过文件的文档", self.stop())
        self.assertIn("文档漂移（0）", self.lint().stdout)

        self.write("src/decision.py", "decision = 3\n")
        self.git("commit", "-qm", "second code change", "--", "src/decision.py")
        for output in (self.stop(), self.lint().stdout):
            for doc, (_, title) in documents.items():
                self.assertIn(f"{doc}「{title}」 → src/decision.py", output)

    def test_newer_document_edit_beats_an_old_check_and_fenced_examples_are_ignored(self):
        text = "# Design\n`src/decision.py`\n"
        self.write("docs/design.md", text)
        self.write("src/decision.py", "decision = 1\n")
        old = self.commit("initial")
        self.write("src/decision.py", "decision = 2\n")
        self.commit("code change")
        self.write("docs/design.md", text + f"\n<!-- 核对: {old[:8]} -->\n\nUpdated design.\n")
        self.commit("update design")
        self.assertNotIn("点名了改过文件的文档", self.stop())
        self.assertIn("文档漂移（0）", self.lint().stdout)

        self.write("src/decision.py", "decision = 3\n")
        current = self.commit("another code change")
        self.write("docs/design.md", text + f"\n```md\n<!-- 核对: `{current}` -->\n```\n")
        self.assertIn("docs/design.md「Design」 → src/decision.py", self.stop())

    def test_merged_check_that_does_not_include_document_edit_keeps_edit_baseline(self):
        doc = "docs/design.md"
        text = "# Design\n`src/decision.py`\n"
        self.write(doc, text)
        self.write("src/decision.py", "decision = 1\n")
        self.commit("initial")
        self.git("branch", "side")
        self.write(doc, text + "\nUpdated design.\n")
        self.commit("update design on main")
        self.git("switch", "-q", "side")
        self.write("src/decision.py", "decision = 2\n")
        checked = self.commit("code change on side")
        self.git("switch", "-q", "-")
        self.git("merge", "--no-ff", "-qm", "merge side", "side")
        self.write(doc, text + f"\nUpdated design.\n\n<!-- 核对: {checked} -->\n")
        output = self.stop()
        self.assertIn("docs/design.md「Design」 → src/decision.py", output)
        self.assertNotIn("文档核对无效", output)

    def test_invalid_document_check_is_reported_even_without_drift_and_keeps_edit_baseline(self):
        names = ("docs/unknown.md", "docs/side.md", "docs/typo.md")
        text = "# Design\n`src/decision.py`\n"
        for doc in names:
            self.write(doc, text)
        self.write("src/decision.py", "decision = 1\n")
        self.commit("initial")
        self.git("switch", "-qc", "side")
        self.write("side.txt", "not on HEAD\n")
        side = self.commit("side only")
        self.git("switch", "-q", "-")
        for doc, stamp in zip(names, ("0" * 40, side, "typo")):
            self.write(doc, text + f"\n<!-- 核对: {stamp} -->\n")
        stop, lint = self.stop(), self.lint().stdout
        self.assertNotIn("点名了改过文件的文档", stop)
        self.assertIn("文档漂移（0）", lint)
        for output in (stop, lint):
            self.assertIn("文档核对无效", output)
            warnings = output.split("文档核对无效", 1)[1]
            for doc in names:
                self.assertIn(doc, warnings)

        self.write("src/decision.py", "decision = 2\n")
        self.git("commit", "-qm", "code change", "--", "src/decision.py")
        for output in (self.stop(), self.lint().stdout):
            for doc in names:
                self.assertIn(f"{doc}「Design」 → src/decision.py", output)

    def test_bare_and_partial_paths_resolve_to_tracked_files(self):
        self.write("docs/design.md", "# Design\n`decision.py` 与 `src/decision.py:decide` 与 `lib/gone.py`\n")
        self.write("app/src/decision.py", "def decide(): return 1\n")
        gone = self.write("pkg/lib/gone.py", "gone = 1\n")
        self.commit("initial")
        self.write("app/src/decision.py", "def decide(): return 2\n")
        gone.unlink()
        self.commit("change referenced file")
        self.assertIn("docs/design.md「Design」 → app/src/decision.py", self.stop())
        result = self.lint()
        missing = result.stdout.split("找不到的路径", 1)[1].split("\n读不了的文档", 1)[0]
        self.assertIn("lib/gone.py", missing)
        self.assertNotIn("decision.py", missing)

    def test_missing_paths_only_reports_files_present_at_document_baseline(self):
        self.write(TABLE, card("断链实现卡", "src/never_existed_impl.py") + card("删文件卡", "src/removed_full.py"))
        self.write(
            "docs/design.md",
            "# Design\n"
            "`src/removed_full.py` `removed_bare.py` `sub/removed_partial.py`\n"
            "`GLOSSARY.md` `docs/decisions.md` `templates/AGENTS.md`\n"
            "`secureapi.ext.eximbay.com/Gateway/krp/payment.jsp` `Chain.gql`\n",
        )
        self.write("docs/sibling.md", "# Sibling\n`src/removed_full.py`\n")
        self.write("docs/rechecked.md", "# Rechecked\n`src/removed_full.py`\n")
        full = self.write("src/removed_full.py", "x = 1\n")
        bare = self.write("pkg/removed_bare.py", "y = 1\n")
        partial = self.write("pkg/sub/removed_partial.py", "z = 1\n")
        initial = self.commit("initial")
        full.unlink()
        bare.unlink()
        partial.unlink()
        after_delete = self.commit("delete cited files")
        self.write("docs/rechecked.md", f"# Rechecked\n`src/removed_full.py`\n\n<!-- 核对: {after_delete[:8]} -->\n")
        self.write("docs/uncommitted.md", "# Draft\n`src/removed_full.py` `never/here.py`\n")

        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        cards = result.stdout.split("待核卡", 1)[1].split("\n文档漂移", 1)[0]
        drift = result.stdout.split("文档漂移", 1)[1].split("\n文档核对无效", 1)[0]
        self.assertIn("删文件卡 ← src/removed_full.py", cards)
        self.assertIn("docs/design.md「Design」 → src/removed_full.py", drift)
        missing = result.stdout.split("找不到的路径", 1)[1].split("\n读不了的文档", 1)[0]
        for expected in (
            f"{TABLE}「断链实现卡」 → src/never_existed_impl.py",
            f"{TABLE}「删文件卡」 → src/removed_full.py",
            "docs/design.md「Design」 → src/removed_full.py",
            "docs/design.md「Design」 → removed_bare.py",
            "docs/design.md「Design」 → sub/removed_partial.py",
            "docs/sibling.md「Sibling」 → src/removed_full.py",
        ):
            self.assertIn(expected, missing)
        for ignored in (
            "GLOSSARY.md",
            "docs/decisions.md",
            "templates/AGENTS.md",
            "secureapi.ext.eximbay.com",
            "Chain.gql",
            "docs/rechecked.md",
            "docs/uncommitted.md",
        ):
            self.assertNotIn(ignored, missing)

        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            with mock.patch.object(doc_sync, "tree_files", wraps=doc_sync.tree_files) as spy:
                output = io.StringIO()
                with redirect_stdout(output):
                    doc_sync.lint(self.root)
                self.assertEqual([call.args[2] for call in spy.call_args_list], [initial, after_delete])
            with mock.patch.object(doc_sync, "tree_files", side_effect=AssertionError("Stop must not scan trees")):
                doc_sync.reminder(self.root, self.root, self.root)
        finally:
            sys.path.remove(str(HOOKS))

    def test_deleted_or_renamed_bare_and_partial_citations_drift_without_extra_git_calls(self):
        self.write(TABLE, card("根路径卡", "removed_bare.py"))
        self.write(
            "docs/design.md",
            "# Design\n`removed_bare.py` `hooks/renamed_part.py` `src/decision.py`\n",
        )
        removed = self.write(".claude/hooks/removed_bare.py", "def run(): return 1\n")
        self.write(".claude/hooks/renamed_part.py", "def part(): return 1\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        removed.unlink()
        self.git("mv", ".claude/hooks/renamed_part.py", ".claude/hooks/renamed_v2.py")
        self.commit("delete bare target and rename partial target")

        stop = self.stop()
        lint = self.lint()
        self.assertEqual((lint.returncode, lint.stderr), (0, ""))
        cards = lint.stdout.split("待核卡", 1)[1].split("\n文档漂移", 1)[0]
        drift = lint.stdout.split("文档漂移", 1)[1].split("\n文档核对无效", 1)[0]
        for expected in (
            "docs/design.md「Design」 → removed_bare.py",
            "docs/design.md「Design」 → hooks/renamed_part.py",
        ):
            self.assertIn(expected, stop)
            self.assertIn(expected, drift)
        self.assertNotIn("src/decision.py", stop)
        self.assertNotIn("src/decision.py", drift)
        self.assertNotIn("根路径卡", stop)
        self.assertNotIn("根路径卡", cards)

        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            with mock.patch.object(doc_sync, "diff_content_paths", wraps=doc_sync.diff_content_paths) as spy:
                doc_sync.reminder(self.root, self.root, self.root)
                self.assertEqual(spy.call_count, 1)
        finally:
            sys.path.remove(str(HOOKS))

    def test_deleted_tracked_symlink_is_reported_as_missing_citation(self):
        self.write("AGENTS.md", "# Rules\n")
        self.write("src/run.py", "def main(): return 0\n")
        (self.root / "CLAUDE.md").symlink_to("AGENTS.md")
        (self.root / "scripts").mkdir()
        (self.root / "scripts/run.py").symlink_to("../src/run.py")
        self.write("docs/design.md", "# Design\n`CLAUDE.md` `scripts/run.py`\n")
        self.commit("initial")
        before = self.lint()
        self.assertEqual((before.returncode, before.stderr), (0, ""))
        self.assertIn("找不到的路径（0）", before.stdout)

        (self.root / "CLAUDE.md").unlink()
        (self.root / "scripts/run.py").unlink()
        self.commit("remove symlinks")
        after = self.lint()
        self.assertEqual((after.returncode, after.stderr), (0, ""))
        missing = after.stdout.split("找不到的路径", 1)[1].split("\n读不了的文档", 1)[0]
        drift = after.stdout.split("文档漂移", 1)[1].split("\n文档核对无效", 1)[0]
        self.assertIn("docs/design.md「Design」 → CLAUDE.md", missing)
        self.assertIn("docs/design.md「Design」 → scripts/run.py", missing)
        self.assertIn("docs/design.md「Design」 → scripts/run.py", drift)
        self.assertNotIn("CLAUDE.md", drift)

    def test_chmod_only_change_is_ignored_while_add_edit_and_delete_still_count(self):
        self.write(TABLE, card("权限判断", "src/script.py"))
        self.write("docs/design.md", "# Design\n`src/script.py` `src/added.py`\n")
        script = self.write("src/script.py", "def decide(): return 1\n")
        self.commit("initial")

        self.git("update-index", "--chmod=+x", "src/script.py")
        self.git("commit", "-qm", "chmod only")
        for output in (self.stop(), self.lint().stdout):
            self.assertNotIn("权限判断", output)
            self.assertNotIn("src/script.py", output)

        self.write("src/added.py", "added = 1\n")
        self.commit("add cited file")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("docs/design.md「Design」 → src/added.py", output)
            self.assertNotIn("权限判断", output)

        script.write_text("def decide(): return 2\n", encoding="utf-8")
        self.git("add", "src/script.py")
        self.git("update-index", "--chmod=-x", "src/script.py")
        self.git("commit", "-qm", "edit content and drop exec bit")
        edited = self.git("rev-parse", "HEAD")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("权限判断", output)
            self.assertIn("docs/design.md「Design」 → src/script.py", output)

        self.write(TABLE, card("权限判断", "src/script.py", checked=f"- 核对: `{edited[:8]}`"))
        self.write("docs/design.md", f"# Design\n`src/script.py` `src/added.py`\n\n<!-- 核对: {edited[:8]} -->\n")
        self.commit("recheck after edit")
        self.assertNotIn("权限判断", self.stop())
        script.unlink()
        self.commit("delete after recheck")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("权限判断", output)
            self.assertIn("docs/design.md「Design」 → src/script.py", output)

    def test_similar_modules_ignores_short_stubs_and_punctuation_only_lines(self):
        for page in ("orders", "tickets"):
            self.write(f"frontend/app/{page}/page.tsx", 'export { default } from "../page";\n')
        brace_heavy = (
            "export function helper(items: string[]) {\n"
            "{\n"
            "  const out = items.map((item) => {\n"
            "    const trimmed = item.trim();\n"
            "    const upper = trimmed.toUpperCase();\n"
            "    return upper;\n"
            "  }\n"
            "  );\n"
            "}\n"
            "  const count = out.length;\n"
            "  return count;\n"
            "}\n"
            "});\n"
        )
        for branch in ("a", "b"):
            self.write(f"svc/{branch}/helper.ts", brace_heavy)
        shared_body = (
            "def parse_ticket(payload):\n"
            "    raw = payload.get('ticket_id', '')\n"
            "    cleaned = raw.strip().upper()\n"
            "    if not cleaned:\n"
            "        return None\n"
            "    parts = cleaned.split('-')\n"
            "    if len(parts) != 2:\n"
            "        return None\n"
        )
        self.write("pkg/a/worker.py", shared_body + "    region = parts[0]\n    return region\n")
        self.write("pkg/b/worker.py", shared_body + "    venue = parts[1]\n    return venue\n")
        # Both >=8 alphanumeric lines, but only 7 shared lines (< SIMILAR_MIN_SHARED).
        seven_shared = "\n".join(shared_body.splitlines()[:7]) + "\n"
        self.write("low_shared/a/codec.py", seven_shared + "    return parts[0]\n")
        self.write("low_shared/b/codec.py", seven_shared + "    return parts[1]\n")
        # Both >=8 alphanumeric lines and 8 shared lines, but ratio 8 / (12 + 12) = 33% < 40%.
        extra_a = "".join(f"    alpha_{i} = {i}\n" for i in range(4))
        extra_b = "".join(f"    beta_{i} = {i}\n" for i in range(4))
        self.write("low_ratio/a/adapter.py", shared_body + extra_a)
        self.write("low_ratio/b/adapter.py", shared_body + extra_b)
        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        similar = result.stdout.split("兄弟目录同名相似模块", 1)[1].split("\n文档字节", 1)[0]
        self.assertIn("pkg/a/worker.py ↔ pkg/b/worker.py", similar)
        self.assertNotIn("page.tsx", similar)
        self.assertNotIn("helper.ts", similar)
        self.assertNotIn("codec.py", similar)
        self.assertNotIn("adapter.py", similar)

    def test_documents_naming_documents_or_symlinks_do_not_drift(self):
        self.write("docs/design.md", "# Design\n`docs/other.md` 与 `grilling` 与 `skills/grilling`\n")
        self.write("docs/other.md", "# Other\n")
        self.write(".agents/skills/grilling/SKILL.md", "x\n")
        (self.root / "skills").mkdir()
        (self.root / "skills/grilling").symlink_to("../.agents/skills/grilling")
        self.commit("initial")
        self.write("docs/other.md", "# Other\n改了\n")
        self.commit("change the other document")
        self.assertNotIn("点名了改过文件的文档", self.stop())
        missing = self.lint().stdout.split("找不到的路径", 1)[1].split("\n\n", 1)[0]
        self.assertNotIn("「Design」 → grilling", missing)

    def test_stop_caps_each_list_and_lint_reports_full_rundown(self):
        self.write(TABLE, "".join(card(f"判断{i}") for i in range(4)) + card("断链卡", "src/gone.py"))
        docs = ["AGENTS.md", "docs/a.md", "docs/b.md", "docs/nested/c.md"]
        for doc in [*docs, "docs/adr/001.md"]:
            self.write(doc, "# Title\n\n## Setup\n`src/decision.py` `src/missing.py`\n"
                       "```md\n`src/example.py`\n```\n")
        self.write("docs/judgments/orphan.md", "orphan\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        missing_src = self.write("src/missing.py", "stale = 1\n")
        self.commit("document behavior")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change behavior")
        missing_src.unlink()
        duplicate = (
            "def normalize_order(record):\n"
            "    raw = record.get('code', '')\n"
            "    cleaned = raw.strip().upper()\n"
            "    if not cleaned:\n"
            "        return None\n"
            "    prefix = cleaned[:3]\n"
            "    number = cleaned[3:].lstrip('0')\n"
            "    tag = f'{prefix}-{number or 0}'\n"
            "    return tag\n"
        )
        for group in ("one", "two"):
            self.write(f"{group}/util.py", duplicate)
        self.write("three/util.py", "OTHER = 1\n")

        output = self.stop()
        self.assertIn("待核卡(共 4 张)", output)
        self.assertIn("点名了改过文件的文档(共 4 条)", output)
        self.assertNotIn("判断3", output)
        self.assertNotIn("docs/nested/c.md", output)
        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        for fragment in ("判断3", "docs/nested/c.md「Setup」", "AGENTS.md「Setup」", "断链卡",
                         "src/missing.py", "孤儿详情文件", "docs/judgments/orphan.md",
                         "one/util.py ↔ two/util.py", "docs/adr/001.md"):
            self.assertIn(fragment, result.stdout)
        self.assertNotIn("docs/adr/001.md「Setup」", result.stdout)
        self.assertNotIn("src/example.py", result.stdout)
        self.assertNotIn("three/util.py", result.stdout)
        self.assertIn(f"{(self.root / 'AGENTS.md').stat().st_size} 字节  AGENTS.md", result.stdout)

    def test_lint_threshold_and_latest_subject(self):
        for i in range(4):
            self.write(f".scratch/archive/{i}/spec.md", "Status: done\n")
        self.commit("initial")
        self.assertNotIn("doc_sync.py lint", self.stop())
        self.write(".scratch/archive/4/spec.md", "Status: done\n")
        self.assertIn("新归档 5 个 Task", self.stop())
        self.commit("docs(lint): check documentation")
        self.write(".scratch/archive/0/spec.md", "Status: done\n\n# 旧归档有编辑\n")
        for i in range(5, 9):
            self.write(f".scratch/archive/{i}/spec.md", "Status: done\n")
        self.commit("archive four\n\ndocs(lint): mentioned in body only")
        self.assertNotIn("doc_sync.py lint", self.stop())
        self.write(".scratch/archive/9/spec.md", "Status: done\n")
        self.assertIn("新归档 5 个 Task", self.stop())

    def test_doc_sync_failure_does_not_drop_other_stop_reminders(self):
        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync
            import stop_guard

            payload = {"cwd": str(self.root), "session_id": SESSION}
            for error in (RuntimeError("failed"), TimeoutError("expired")):
                with mock.patch.object(doc_sync, "reminder", side_effect=error), \
                     mock.patch.object(stop_guard, "twin_reminder", return_value="同类提醒"), \
                     mock.patch.object(stop_guard, "judgment_reminder", return_value="形状提醒"):
                    result = stop_guard.task_reminder(payload, self.root, self.root, self.root)
                    self.assertIn("验收项已全部勾上", result)
            with mock.patch.object(doc_sync, "reminder", side_effect=TimeoutError("expired")), \
                 mock.patch.object(stop_guard, "twin_reminder", return_value="同类提醒"), \
                 mock.patch.object(stop_guard, "judgment_reminder", return_value="形状提醒"), \
                 mock.patch.object(stop_guard.json, "load", return_value=payload):
                result = stop_guard.main()["hookSpecificOutput"]["additionalContext"]
                self.assertIn("验收项已全部勾上", result)
                self.assertIn("同类提醒", result)
                self.assertIn("形状提醒", result)
                self.assertNotIn("expired", result)
        finally:
            sys.path.remove(str(HOOKS))
