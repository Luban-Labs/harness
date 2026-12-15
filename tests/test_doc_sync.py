"""Exercise document checks against real commit history and the public Stop hook."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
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
        # A fixture under the source worktree must resolve its own lint root.
        self.write(TABLE, "")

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
        table = self.root / TABLE
        table.unlink()
        table.parent.rmdir()
        table.parent.parent.rmdir()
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
        self.assertNotIn("链接后面的卡", self.run_session({"cwd": str(self.root)}))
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
        self.assertNotIn("链接后面的卡", self.run_session({"cwd": str(self.root)}))
        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("链接后面的卡", result.stdout)

    def test_directory_implementation_is_missing_in_session_start_and_lint(self):
        self.write("src/decision.py", "def decide(): return 1\n")
        (self.root / "alias.py").symlink_to("src/decision.py")
        self.write(TABLE, (card("目录引用", "docs").replace("docs:decide", "docs:judge")
                           + card("仓内文件链接", "alias.py")))
        output = self.run_session({"cwd": str(self.root)})
        context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("目录引用、仓内文件链接", context)
        self.assertTrue(context.endswith(";唯一实现路径找不到:目录引用"), context)

        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn(f"找不到的路径（1）\n  {TABLE}「目录引用」 → docs\n", result.stdout)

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

    def test_lint_trend_tracks_bytes_cards_and_bloat(self):
        self.write("AGENTS.md", "# Rules\n")
        self.write(TABLE, card("第一卡"))
        self.write("docs/guide.md", "# Guide\n基础说明\n")
        self.commit("initial docs")

        before_lint = self.lint()
        self.assertEqual((before_lint.returncode, before_lint.stderr), (0, ""))
        trend = before_lint.stdout.split("较上次 lint", 1)[1].split("\ndocs 外的大 Markdown", 1)[0]
        total0 = sum((self.root / p).stat().st_size for p in ("AGENTS.md", TABLE, "docs/guide.md"))
        self.assertIn(f"总字节: {total0}（尚无 docs(lint): 提交，按已提交内容计）", trend)
        self.assertIn("判断表卡片: 1", trend)
        self.assertNotIn("膨胀", trend)

        self.write("docs/guide.md", "# Guide\n精简后\n")
        lint_commit = self.commit("docs(lint): initial cleanup")
        base_bytes = sum((self.root / p).stat().st_size for p in ("AGENTS.md", TABLE, "docs/guide.md"))

        # Mentioning docs(lint): only in commit body must not reset the baseline.
        self.write("docs/guide.md", "# Guide\n精简后\n新增一大段赘述" + "字" * 50 + "\n")
        self.commit("feat: grow docs\n\ndocs(lint): body mention only")
        grown_bytes = sum((self.root / p).stat().st_size for p in ("AGENTS.md", TABLE, "docs/guide.md"))
        bloated = self.lint()
        self.assertEqual((bloated.returncode, bloated.stderr), (0, ""))
        trend = bloated.stdout.split("较上次 lint", 1)[1].split("\ndocs 外的大 Markdown", 1)[0]
        self.assertIn(
            f"总字节: {base_bytes} → {grown_bytes}（+{grown_bytes - base_bytes}，相对 {lint_commit[:7]}，按已提交内容计）",
            trend,
        )
        self.assertIn("判断表卡片: 1 → 1（+0）", trend)
        self.assertIn("膨胀", trend)

        # Adding a card alongside byte growth is not flagged as bloat.
        self.write(TABLE, card("第一卡") + card("第二卡"))
        self.commit("add second card")
        with_card = self.lint()
        trend = with_card.stdout.split("较上次 lint", 1)[1].split("\ndocs 外的大 Markdown", 1)[0]
        self.assertIn("判断表卡片: 1 → 2（+1）", trend)
        self.assertNotIn("膨胀", trend)

        # Shrinking bytes with unchanged card count is not flagged as bloat.
        self.write(TABLE, card("第一卡"))
        self.write("docs/guide.md", "# G\n")
        self.commit("trim docs")
        trimmed = self.lint()
        trend = trimmed.stdout.split("较上次 lint", 1)[1].split("\ndocs 外的大 Markdown", 1)[0]
        self.assertIn("判断表卡片: 1 → 1（+0）", trend)
        self.assertNotIn("膨胀", trend)

    def test_card_newer_edit_beats_valid_explicit_check(self):
        self.write("src/decision.py", "def decide(): return 1\n")
        parent = self.commit("initial code")
        # Same commit edits code and adds a card pointing 核对: to parent commit.
        self.write("src/decision.py", "def decide(): return 2\n")
        self.write(TABLE, card("同提交卡", checked=f"- 核对: `{parent[:8]}`"))
        self.commit("change code and add card with parent check")
        self.assertNotIn("同提交卡", self.stop())
        self.assertIn("待核卡（0）", self.lint().stdout)

        # Two cards share an older valid check; only the second card is edited after a code change.
        self.write(TABLE, card("未改卡", checked=f"- 核对: `{parent[:8]}`")
                   + card("后改卡", checked=f"- 核对: `{parent[:8]}`"))
        c1 = self.commit("add two cards")
        self.write(TABLE, card("未改卡", checked=f"- 核对: `{c1[:8]}`")
                   + card("后改卡", checked=f"- 核对: `{c1[:8]}`"))
        self.commit("stamp both at c1")
        self.write("src/decision.py", "def decide(): return 3\n")
        self.commit("change code again")
        self.write(TABLE, card("未改卡", checked=f"- 核对: `{c1[:8]}`")
                   + card("后改卡", checked=f"- 核对: `{c1[:8]}`", extra="已同步"))
        self.commit("revise only second card without bumping stamp")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("未改卡", output)
            self.assertNotIn("后改卡", output)

        # A subsequent code change flags the second card too (baseline is its newer edit commit).
        self.write("src/decision.py", "def decide(): return 4\n")
        self.commit("change code after card edit")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("未改卡", output)
            self.assertIn("后改卡", output)

        # A merged side-branch check that does not cover a later main-branch card edit keeps the edit baseline.
        self.write("src/side.py", "v = 1\n")
        self.write(TABLE, card("分支卡", "src/side.py"))
        self.commit("base for branch test")
        self.git("branch", "side")
        self.write(TABLE, card("分支卡", "src/side.py", extra="主干更新"))
        self.commit("edit card on main")
        self.git("switch", "-q", "side")
        self.write("src/side.py", "v = 2\n")
        side_commit = self.commit("change code on side")
        self.git("switch", "-q", "-")
        self.git("merge", "--no-ff", "-qm", "merge side", "side")
        self.write(TABLE, card("分支卡", "src/side.py", extra="主干更新", checked=f"- 核对: `{side_commit}`"))
        output = self.stop()
        self.assertIn("分支卡 ← src/side.py", output)
        self.assertNotIn("核对无效", output)

    def test_bare_filename_resolves_only_when_unique_and_partial_path_still_matches(self):
        self.write("docs/design.md",
                   "# Design\n`unique_mod.py` `runtime.py` `root_dup.py` `triage-labels.md` "
                   "`sub/shared.py` `dup_gone.py` `root_gone.py` `one_gone.py`\n")
        self.write("pkg/unique_mod.py", "u = 1\n")
        self.write("a/runtime.py", "r = 1\n")
        self.write("b/runtime.py", "r = 2\n")
        self.write("root_dup.py", "rd = 1\n")
        self.write("pkg/root_dup.py", "rd = 2\n")
        self.write(".agents/skills/setup/triage-labels.md", "# Labels\n")
        self.write("vendor/matt/setup/triage-labels.md", "# Labels\n")
        self.write("one/sub/shared.py", "s = 1\n")
        self.write("two/sub/shared.py", "s = 2\n")
        dup1 = self.write("x/dup_gone.py", "d = 1\n")
        dup2 = self.write("y/dup_gone.py", "d = 2\n")
        root_gone1 = self.write("root_gone.py", "rg = 1\n")
        root_gone2 = self.write("sub/root_gone.py", "rg = 2\n")
        one_gone = self.write("z/one_gone.py", "o = 1\n")
        self.commit("initial")
        # An untracked file sharing unique_mod.py's basename must not affect tracked uniqueness.
        self.write("untracked/unique_mod.py", "untracked = 1\n")

        self.write("pkg/unique_mod.py", "u = 2\n")
        self.write("a/runtime.py", "r = 10\n")
        self.write("b/runtime.py", "r = 20\n")
        self.write("root_dup.py", "rd = 10\n")
        self.write("pkg/root_dup.py", "rd = 20\n")
        self.write("two/sub/shared.py", "s = 20\n")
        dup1.unlink()
        dup2.unlink()
        root_gone1.unlink()
        root_gone2.unlink()
        one_gone.unlink()
        self.git("add", "-u")
        self.git("commit", "-qm", "modify and delete files")

        stop = self.stop()
        lint = self.lint()
        self.assertEqual((lint.returncode, lint.stderr), (0, ""))
        drift = lint.stdout.split("文档漂移", 1)[1].split("\n文档核对无效", 1)[0]
        missing = lint.stdout.split("找不到的路径", 1)[1].split("\n读不了的文档", 1)[0]
        for output in (stop, drift):
            self.assertIn("docs/design.md「Design」 → pkg/unique_mod.py", output)
            self.assertIn("docs/design.md「Design」 → two/sub/shared.py", output)
            self.assertIn("docs/design.md「Design」 → one_gone.py", output)
            for ignored in ("runtime.py", "root_dup.py", "triage-labels.md", "dup_gone.py", "root_gone.py"):
                self.assertNotIn(ignored, output)
        self.assertIn("docs/design.md「Design」 → one_gone.py", missing)
        for ignored in ("runtime.py", "root_dup.py", "triage-labels.md", "dup_gone.py", "root_gone.py"):
            self.assertNotIn(ignored, missing)

    def test_broken_links_checks_relative_file_existence(self):
        self.write("docs/adr/0001-choice.md", "# 决策\n见 [不存在文件](../never-existed-adr.md)\n")
        self.write("docs/中文目标.md", "# 中文目标\n")
        self.write("docs/guide.md", (
            "# 指南\n\n"
            "## 本页标题\n"
            "- 正常文件与带锚点: [好链](中文目标.md#任意锚点)\n"
            "- URL 编码中文: [编码](%E4%B8%AD%E6%96%87%E7%9B%AE%E6%A0%87.md#节)\n"
            "- 纯锚点跳过: [本页](#不查锚点)\n"
            "- 目录链接: [决策目录](adr/)\n"
            "- 外部与邮箱跳过: [网](https://example.invalid/404) [旧](http://example.invalid) [邮](mailto:a@example.invalid)\n"
            "- 行内代码跳过: `[假链](missing-in-code.md)` 但 [`带代码文字`](中文目标.md)\n"
            "```md\n[围栏内跳过](missing-in-fence.md)\n```\n"
            "- 断链1 缺文件(基线从未存在也报): [缺文件](never-created.md)\n"
            "- 断链2 缺文件带锚点: [缺文件锚](never-created.md#节)\n"
            "- 断链3 越出项目根: [越界](../../outside.md)\n"
            "- 断链4 带代码文字的断链: [`断`](missing-code-label.md)\n"
            "- 断链5 缺目录: [缺目录](missing-dir/)\n"
        ))
        self.commit("add docs with links")

        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        broken = result.stdout.split("断开的链接", 1)[1].split("\n判断表形状", 1)[0]
        self.assertIn("断开的链接（6）", result.stdout)
        for expected in (
            "docs/adr/0001-choice.md「决策」 → ../never-existed-adr.md",
            "docs/guide.md「本页标题」 → never-created.md",
            "docs/guide.md「本页标题」 → never-created.md#节",
            "docs/guide.md「本页标题」 → ../../outside.md",
            "docs/guide.md「本页标题」 → missing-code-label.md",
            "docs/guide.md「本页标题」 → missing-dir/",
        ):
            self.assertIn(expected, broken)
        for ignored in (
            "中文目标.md",
            "#不查锚点",
            "→ adr/",
            "example.invalid",
            "missing-in-code.md",
            "missing-in-fence.md",
        ):
            self.assertNotIn(ignored, broken)

    def test_lint_reports_open_pending_items_and_large_outside_markdown(self):
        self.write(TABLE, (
            card("已收口卡")
            + "## 句号无卡\n- 定义: 句号无定义\n- 唯一实现: `src/decision.py:decide`\n- 语义例外: 无\n- 待收口: 无。\n\n"
            + "## 单条卡\n- 定义: 单条定义\n- 唯一实现: `src/decision.py:decide`\n- 语义例外: 无\n- 待收口: 另有一份\n\n"
            + "## 多条卡\n- 定义: 多条定义\n- 唯一实现: `src/decision.py:decide`\n- 语义例外: 无\n- 待收口:\n  - 副本一\n  - 副本二\n\n"
        ))
        self.write("src/decision.py", "def decide(): return 1\n")
        self.write("AGENTS.md", "a" * 9000)
        self.write("docs/big.md", "b" * 9000)
        self.write(".scratch/t/spec.md", "c" * 9000)
        self.write(".agents/skills/s/SKILL.md", "d" * 9000)
        self.write(".claude/notes.md", "e" * 9000)
        self.write("vendor/pkg/README.md", "f" * 9000)
        self.write("node_modules/pkg/README.md", "g" * 9000)
        self.write("sub/.agents/skills/x/SKILL.md", "h" * 9000)
        self.write("exact.md", "x" * 8192)
        self.write("notes/big.md", "y" * 8193)
        self.write("sub/docs/nested.md", "z" * 9500)
        self.commit("add table and markdown files")
        # Untracked large markdown must be ignored.
        self.write("untracked_big.md", "u" * 9000)

        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        pending = result.stdout.split("未清待收口", 1)[1].split("\n孤儿详情", 1)[0]
        self.assertIn("未清待收口（2）", result.stdout)
        self.assertIn("单条卡（1 条）", pending)
        self.assertIn("多条卡（2 条）", pending)
        self.assertNotIn("已收口卡", pending)
        self.assertNotIn("句号无卡", pending)

        outside = result.stdout.split("docs 外的大 Markdown", 1)[1].split("\n返工线索", 1)[0]
        self.assertIn("docs 外的大 Markdown（2）", result.stdout)
        self.assertIn("9500 字节  sub/docs/nested.md", outside)
        self.assertIn("8193 字节  notes/big.md", outside)
        for excluded in (
            "AGENTS.md", "docs/big.md", ".scratch/", ".agents/", ".claude/",
            "vendor/", "node_modules/", "exact.md", "untracked_big.md",
        ):
            self.assertNotIn(excluded, outside)

    def test_stop_skips_lint_only_checks(self):
        self.write("AGENTS.md", "# Rules\n[断](missing.md)\n")
        self.write(TABLE, "## 挂着卡\n- 定义: 定义\n- 唯一实现: `src/decision.py:decide`\n- 语义例外: 无\n- 待收口: 未收\n")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.write("big.md", "x" * 9000)
        self.commit("docs(lint): initial")

        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            with mock.patch.object(doc_sync, "lint_trend", side_effect=AssertionError("Stop must not run lint_trend")), \
                 mock.patch.object(doc_sync, "broken_links", side_effect=AssertionError("Stop must not run broken_links")), \
                 mock.patch.object(doc_sync, "open_pending_items", side_effect=AssertionError("Stop must not run open_pending_items")), \
                 mock.patch.object(doc_sync, "large_outside_markdown", side_effect=AssertionError("Stop must not run large_outside_markdown")), \
                 mock.patch.object(doc_sync, "rework_signals", side_effect=AssertionError("Stop must not run rework_signals")), \
                 mock.patch.object(doc_sync, "last_lint_observations", side_effect=AssertionError("Stop must not run last_lint_observations")):
                doc_sync.reminder(self.root, self.root, self.root)
        finally:
            sys.path.remove(str(HOOKS))

    def test_card_stamp_only_rewrite_does_not_advance_baseline(self):
        self.write("src/decision.py", "def decide(): return 1\n")
        checked = self.commit("initial code")
        self.write(TABLE, card("缩写核对卡", checked=f"- 核对: `{checked}`"))
        self.commit("add card with full hash")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change implementation")
        # Only abbreviating the 核对: hash without changing the card body must keep baseline at `checked`.
        self.write(TABLE, card("缩写核对卡", checked=f"- 核对: `{checked[:8]}`"))
        self.commit("abbreviate check hash only")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("缩写核对卡 ← src/decision.py", output)

    def test_partial_path_with_spaces_resolves_to_tracked_file(self):
        self.write("docs/design.md", "# Design\n`sub dir/run.py`\n")
        self.write("lib/sub dir/run.py", "run = 1\n")
        self.commit("initial")
        self.write("lib/sub dir/run.py", "run = 2\n")
        self.commit("change spaced file")
        for output in (self.stop(), self.lint().stdout):
            self.assertIn("docs/design.md「Design」 → lib/sub dir/run.py", output)

    def test_ambiguous_short_check_hash_is_invalid(self):
        self.write("src/decision.py", "def decide(): return 1\n")
        commit = self.commit("initial")
        self.write(TABLE, card("歧义短号卡", checked=f"- 核对: `{commit[:8]}`"))
        self.commit("add card")
        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            orig_git = doc_sync.git

            def ambiguous_rev_parse(cwd, deadline, *args):
                if args[:2] == ("rev-parse", "--verify") and args[2] == f"{commit[:8]}^{{commit}}":
                    return None
                return orig_git(cwd, deadline, *args)

            with mock.patch.object(doc_sync, "git", side_effect=ambiguous_rev_parse):
                cards, *_ = doc_sync.document_checks(self.root, time.monotonic() + 10)
            self.assertEqual(cards, [("歧义短号卡", [], True)])
        finally:
            sys.path.remove(str(HOOKS))

    def test_is_ancestor_memoizes_and_enforces_deadline(self):
        self.write("src/decision.py", "v = 1\n")
        c1 = self.commit("first")
        self.write("src/decision.py", "v = 2\n")
        c2 = self.commit("second")
        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            cache = {}
            with mock.patch.object(doc_sync, "git_run", wraps=doc_sync.git_run) as spy:
                deadline = time.monotonic() + 10
                self.assertTrue(doc_sync.is_ancestor(self.root, deadline, c1, c2, cache))
                self.assertTrue(doc_sync.is_ancestor(self.root, deadline, c1, c2, cache))
                self.assertEqual(spy.call_count, 1)
            with self.assertRaises(TimeoutError):
                doc_sync.is_ancestor(self.root, time.monotonic() - 1, c1, c2)
        finally:
            sys.path.remove(str(HOOKS))

    def test_unborn_head_vs_git_history_failure(self):
        # Unborn repository (no commits yet) must succeed cleanly with empty head.
        self.write(TABLE, card("未提交卡"))
        self.write("src/decision.py", "v = 1\n")
        lint_unborn = self.lint()
        self.assertEqual((lint_unborn.returncode, lint_unborn.stderr), (0, ""))
        self.assertIn("尚无 docs(lint): 提交", lint_unborn.stdout)

        commit = self.commit("initial")
        self.write(TABLE, card("有效卡", checked=f"- 核对: `{commit[:8]}`"))
        self.commit("add valid check")
        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            orig_git = doc_sync.git
            orig_run = doc_sync.git_run

            def fail_head(cwd, deadline, *args):
                if args[:2] == ("rev-parse", "--verify") and args[2] == "HEAD":
                    return None
                if args[:1] == ("symbolic-ref",):
                    return None
                return orig_git(cwd, deadline, *args)

            with mock.patch.object(doc_sync, "git", side_effect=fail_head):
                with self.assertRaises(RuntimeError):
                    doc_sync.document_checks(self.root, time.monotonic() + 10)

            def fail_merge_base(root, deadline, *args):
                if args[:2] == ("merge-base", "--is-ancestor"):
                    return subprocess.CompletedProcess(args, 128, b"", b"fatal: error")
                return orig_run(root, deadline, *args)

            with mock.patch.object(doc_sync, "git_run", side_effect=fail_merge_base):
                with self.assertRaises(RuntimeError):
                    doc_sync.is_ancestor(self.root, time.monotonic() + 10, commit, "0" * 40)
        finally:
            sys.path.remove(str(HOOKS))

    def test_implicit_checks_handles_newline_subdir(self):
        sub = self.root / "sub\ndir"
        (sub / "src").mkdir(parents=True)
        (sub / "docs/rules").mkdir(parents=True)
        (sub / "src/decision.py").write_text("v = 1\n", encoding="utf-8")
        (sub / TABLE).write_text(card("换行目录卡"), encoding="utf-8")
        self.commit("initial in newline subdir")
        (sub / "src/decision.py").write_text("v = 2\n", encoding="utf-8")
        self.commit("change in newline subdir")

        sys.path.insert(0, str(HOOKS))
        try:
            import doc_sync

            cards, *_ = doc_sync.document_checks(sub, time.monotonic() + 10)
            self.assertEqual(cards, [("换行目录卡", ["src/decision.py"], False)])
        finally:
            sys.path.remove(str(HOOKS))

    def test_lint_trend_handles_crlf_checkout_without_false_bloat(self):
        self.write(".gitattributes", "*.md text eol=crlf\n")
        agents_text, guide_text = "line1\nline2\n", "# Title\nbody\n"
        self.write("AGENTS.md", agents_text)
        self.write("docs/guide.md", guide_text)
        lint_commit = self.commit("docs(lint): crlf baseline")
        (self.root / "AGENTS.md").unlink()
        (self.root / "docs/guide.md").unlink()
        self.git("checkout", "--", "AGENTS.md", "docs/guide.md")
        self.assertIn(b"\r\n", (self.root / "AGENTS.md").read_bytes())
        expected_blob_bytes = len(agents_text.encode("utf-8")) + len(guide_text.encode("utf-8"))

        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        trend = result.stdout.split("较上次 lint", 1)[1].split("\ndocs 外的大 Markdown", 1)[0]
        self.assertIn(
            f"总字节: {expected_blob_bytes} → {expected_blob_bytes}（+0，相对 {lint_commit[:7]}，按已提交内容计）",
            trend,
        )
        self.assertNotIn("膨胀", trend)

    def test_rework_signals_reports_reverts_and_repeated_fix_files(self):
        self.write("src/app.py", "v = 1\n")
        self.write("tests/test_app.py", "assert True\n")
        self.write("src/once.py", "v = 1\n")
        self.write("docs/notes.md", "v1\n")
        self.commit("feat: initial")

        # Baseline lint commit resets the rework window.
        self.git("commit", "--allow-empty", "-qm", "docs(lint): baseline")

        # Two fixes on src/app.py (one on a merged branch), two fixes on tests/test_app.py,
        # one fix on src/once.py, two fixes on docs/notes.md and .scratch/spec.md (excluded),
        # plus one git-style revert and one conventional revert (with empty tree).
        self.write("src/app.py", "v = 2\n")
        self.write("docs/notes.md", "v2\n")
        self.write(".scratch/active/spec.md", f"Status: in-progress\n会话: {SESSION}\n\n## 验收\n- [x] [我] 已验\n\n## 进展\n")
        fix1 = self.commit("fix: first patch")

        self.git("switch", "-qc", "side-fix")
        self.write("src/app.py", "v = 3\n")
        self.write("src/once.py", "v = 2\n")
        self.write("tests/test_app.py", "assert 1 == 1\n")
        fix2 = self.commit("fix(core)!: second patch on branch")
        self.git("switch", "-q", "-")
        self.git("merge", "--no-ff", "-qm", "merge side-fix", "side-fix")

        self.write("tests/test_app.py", "assert 2 == 2\n")
        self.write("docs/notes.md", "v3\n")
        self.write(".scratch/active/spec.md", f"Status: in-progress\n会话: {SESSION}\n\n## 验收\n- [x] [我] 已验\n\n## 进展\n- note\n")
        fix3 = self.commit("fix(test): stabilize test")

        self.git("commit", "--allow-empty", "-qm", 'Revert "feat: bad rollout"')
        rev1 = self.git("rev-parse", "HEAD")
        self.write("src/once.py", "v = 1\n")
        rev2 = self.commit("revert(core): undo once")

        result = self.lint()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        rework = result.stdout.split("返工线索", 1)[1].split("\n上次观察", 1)[0]
        self.assertIn("返工线索（4）", result.stdout)
        self.assertIn(f"回退: {rev2[:7]} revert(core): undo once", rework)
        self.assertIn(f'回退: {rev1[:7]} Revert "feat: bad rollout"', rework)
        self.assertIn(f"反复修复: src/app.py（2 次 fix: {fix2[:7]}, {fix1[:7]}）", rework)
        self.assertIn(f"反复修复: tests/test_app.py（2 次 fix: {fix3[:7]}, {fix2[:7]}）", rework)
        for ignored in ("src/once.py", "docs/notes.md", ".scratch/active/spec.md"):
            self.assertNotIn(ignored, rework)

        # Next docs(lint): resets rework window back to 0.
        self.git("commit", "--allow-empty", "-qm", "docs(lint): clean slate")
        cleared = self.lint()
        self.assertEqual((cleared.returncode, cleared.stderr), (0, ""))
        self.assertIn("返工线索（0）", cleared.stdout)

    def test_last_lint_observations_reads_body_skips_fences_and_flags_overflow(self):
        self.write("src/app.py", "v = 1\n")
        self.commit("feat: initial")
        self.assertIn("上次观察（0）", self.lint().stdout)

        # First lint with 2 real observations, one fenced example, and one "无".
        body = (
            "docs(lint): first pass\n\n"
            "摘要行不算观察。\n"
            "观察: 路由改动漏更新前端表 | 计次: 2 | 证据: a1b2c3d\n"
            "- 观察：Windows 路径大小写 | 计次: 1 | 证据: b2c3d4e\n"
            "观察: 无\n"
            "```md\n"
            "观察: 围栏里的示例不能算\n"
            "```\n"
        )
        self.git("commit", "--allow-empty", "-qm", body)
        first = self.lint()
        self.assertEqual((first.returncode, first.stderr), (0, ""))
        obs = first.stdout.split("上次观察", 1)[1]
        self.assertIn("上次观察（2）", first.stdout)
        self.assertIn("路由改动漏更新前端表 | 计次: 2 | 证据: a1b2c3d", obs)
        self.assertIn("Windows 路径大小写 | 计次: 1 | 证据: b2c3d4e", obs)
        self.assertNotIn("围栏里的示例不能算", obs)
        self.assertNotIn("超限", obs)

        # Overflow (>15 items) in the latest docs(lint): commit flags overflow in header without inflating count.
        overflow = "docs(lint): second pass\n\n" + "\n".join(
            f"观察: 条目 {i} | 计次: 1 | 证据: {i:07x}" for i in range(1, 17)
        )
        self.git("commit", "--allow-empty", "-qm", overflow)
        second = self.lint()
        self.assertEqual((second.returncode, second.stderr), (0, ""))
        obs2 = second.stdout.split("上次观察", 1)[1]
        self.assertIn("上次观察（16，超上限 15 条，请晋升或淘汰）", second.stdout)
        self.assertIn("条目 16 | 计次: 1 | 证据: 0000010", obs2)
        self.assertNotIn("路由改动漏更新前端表", obs2)

    def test_rework_signals_in_subdir_keeps_empty_reverts_and_repo_window(self):
        # Subdirectory project with its own .scratch/ and docs/rules/core-judgments.md.
        self.write("sub/.scratch/.gitkeep", "")
        self.write("sub/docs/rules/core-judgments.md", "")
        self.write("sub/mod.py", "v = 0\n")
        self.commit("feat: init sub")
        self.write("sub/mod.py", "v = 1\n")
        self.commit("fix: old fix 1")
        self.write("sub/mod.py", "v = 2\n")
        self.commit("fix: old fix 2")

        # Push 45 unrelated root commits + 2 sibling fixes + 1 empty revert + 2 new fixes in sub/ (50 commits total).
        for i in range(45):
            self.write("other/file.py", f"x = {i}\n")
            self.commit(f"chore: other {i}")
        self.write("other/sibling.py", "s = 1\n")
        self.commit("fix: sibling 1")
        self.write("other/sibling.py", "s = 2\n")
        self.commit("fix: sibling 2")
        self.git("commit", "--allow-empty", "-qm", 'Revert "empty in window"')
        empty_rev = self.git("rev-parse", "HEAD")
        self.write("sub/fresh.py", "a = 1\n")
        f1 = self.commit("fix: fresh 1")
        self.write("sub/fresh.py", "a = 2\n")
        f2 = self.commit("fix: fresh 2")

        sub = self.root / "sub"
        res = subprocess.run([sys.executable, str(HOOKS / "doc_sync.py"), "lint"],
                             cwd=sub, env=self.env, text=True, capture_output=True, timeout=20)
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        rework = res.stdout.split("返工线索", 1)[1].split("\n上次观察", 1)[0]
        self.assertIn("返工线索（2）", res.stdout)
        self.assertIn(f'回退: {empty_rev[:7]} Revert "empty in window"', rework)
        self.assertIn(f"反复修复: fresh.py（2 次 fix: {f2[:7]}, {f1[:7]}）", rework)
        self.assertNotIn("mod.py", rework)
        self.assertNotIn("sibling.py", rework)
