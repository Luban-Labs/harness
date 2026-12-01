"""Exercise document checks against real commit history and the public Stop hook."""

import json
import os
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

    def test_a_card_deletion_is_a_section_change_and_reverted_code_still_counts(self):
        self.write(TABLE, card("有删减的卡", extra="待删字") + card("无改动的卡"))
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change")
        self.write("src/decision.py", "def decide(): return 1\n")
        self.commit("revert body")
        self.write(TABLE, card("有删减的卡") + card("无改动的卡"))
        self.commit("delete text from first card")
        output = self.stop()
        self.assertIn("无改动的卡", output)
        self.assertNotIn("有删减的卡", output)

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
        self.assertIn("分支判断", self.stop())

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

    def test_bare_and_partial_paths_resolve_to_tracked_files(self):
        self.write("docs/design.md", "# Design\n`decision.py` 与 `src/decision.py:decide` 与 `lib/gone.py`\n")
        self.write("app/src/decision.py", "def decide(): return 1\n")
        self.commit("initial")
        self.write("app/src/decision.py", "def decide(): return 2\n")
        self.commit("change referenced file")
        self.assertIn("docs/design.md「Design」 → app/src/decision.py", self.stop())
        result = self.lint()
        missing = result.stdout.split("找不到的路径", 1)[1].split("\n\n", 1)[0]
        self.assertIn("lib/gone.py", missing)
        self.assertNotIn("decision.py", missing)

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
        self.commit("document behavior")
        self.write("src/decision.py", "def decide(): return 2\n")
        self.commit("change behavior")
        for group in ("one", "two"):
            self.write(f"{group}/util.py", "def use(value):\n    return value or 0\n")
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
