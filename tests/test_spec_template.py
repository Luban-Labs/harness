"""Black-box coverage for spec creation and the seventh Stop reminder."""

import json
import os
import re
import subprocess
import sys

from hook_support import HookCase, SESSION_START


SESSION = "cb260c48-3465-481c-9e57-cea155732e77"
PROGRESS = "- 10-22 09:00 done: 已完成 | next: 你: 确认"
NOT_DOING = "- 已填(出处:owner「已填」)"


class SpecTemplateTest(HookCase):
    def command(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(SESSION_START), *args], cwd=cwd or self.root,
            text=True, capture_output=True, timeout=60,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def create(self, name="task", kind=None):
        args = ["--new-task", name]
        if kind is not None:
            args.extend(["--kind", kind])
        result = self.command(*args)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        spec = self.root / ".scratch" / name / "spec.md"
        self.assertTrue(result.stdout.startswith(str(spec.resolve())), result.stdout)
        self.assertIn("已备齐 harness 骨架", result.stdout)
        return spec

    def ready_spec(self, kind=None, session=SESSION):
        spec = self.create(kind=kind)
        text = re.sub(r"<[^<>]+>", "已填", spec.read_text(encoding="utf-8"))
        header = "Status: in-progress"
        if session:
            header += "\n会话: " + session
        if kind:
            header += "\n类型: " + kind
        text = text.replace("Status: ready-for-agent", header)
        text = text.replace("## 验收", "## 不做\n\n" + NOT_DOING + "\n\n## 验收")
        text = text.replace("## 进展\n", "## 进展\n" + PROGRESS + "\n")
        spec.write_text(text, encoding="utf-8")
        return spec

    def message(self, **extra):
        payload = {"cwd": str(self.root), "session_id": SESSION,
                   "stop_hook_active": False, **extra}
        output = self.run_stop(payload)
        if not output:
            return ""
        value = json.loads(output)
        return value.get("reason", value.get("hookSpecificOutput", {}).get("additionalContext"))

    def test_generates_the_same_skeleton_with_or_without_legacy_kind(self):
        for name, kind in (("bare", None), ("legacy", "其它")):
            with self.subTest(kind=kind):
                spec = self.create(name, kind)
                text = spec.read_text(encoding="utf-8")
                self.assertTrue(text.startswith("Status: ready-for-agent\n建单: <命中哪条>\n"))
                self.assertIn(f"# {name}\n", text)
                self.assertIn("目标: <一句话>", text)
                self.assertNotIn("类型:", text)
                self.assertEqual(re.findall(r"^## (.+)$", text, flags=re.M), ["验收", "进展"])
        self.assertIn("待开工 Task: bare, legacy;", self.command("--board").stdout)

    def test_rejects_invalid_names_and_arguments_and_refuses_symlinked_specs(self):
        for name in ("", "a/b", "a\\b", "a\nb", "a\rb", ".hidden", "archive"):
            with self.subTest(name=name):
                result = self.command("--new-task", name)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(len(result.stderr.splitlines()), 1)
                self.assertNotIn("Traceback", result.stderr)
        for args in (("--new-task", "x", "--unknown", "value"),
                     ("--new-task",), ("--kind", "功能"),
                     ("--new-task", "x", "--kind", "功能", "--cwd")):
            with self.subTest(args=args):
                result = self.command(*args)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(len(result.stderr.splitlines()), 1)
        folder = self.root / ".scratch" / "taken"
        folder.mkdir()
        target = self.root / "existing.md"
        target.write_text("original", encoding="utf-8")
        (folder / "spec.md").symlink_to(target)
        result = self.command("--new-task", "taken")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(target.read_text(encoding="utf-8"), "original")

    def test_supplements_existing_matt_spec_byte_for_byte_and_is_idempotent(self):
        folder = self.root / ".scratch/matt"
        (folder / "issues").mkdir(parents=True)
        ticket = folder / "issues/01.md"
        ticket.write_bytes(b"original ticket")
        spec = folder / "spec.md"
        original = ("# Matt spec\r\n\r\n## Problem Statement\r\n\r\n"
                    "正文保留尾部空格  \r\n\r\n## Solution\r\n"
                    "```md\r\n## 验收\r\n## 进展\r\n```\r\n"
                    "final line without terminator").encode()
        spec.write_bytes(original)
        result = self.command("--new-task", "matt", "--cwd", str(self.root))
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        expected = (b"Status: ready-for-agent\r\n" + "建单:\r\n\r\n".encode()
                    + original + "\r\n\r\n## 验收\r\n\r\n## 进展\r\n".encode())
        self.assertEqual(spec.read_bytes(), expected)
        self.assertEqual(ticket.read_bytes(), b"original ticket")
        self.assertIn("待开工 Task: matt;", self.command("--board").stdout)
        mtime = spec.stat().st_mtime_ns
        result = self.command("--new-task", "matt", "--kind", "任意")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((spec.read_bytes(), spec.stat().st_mtime_ns), (expected, mtime))
        base = 1_900_000_000_000_000_000
        self.set_mtime(spec, base + 300)
        log = self.transcript(*self.claude_call("Edit", {"file_path": str(spec)}, base + 200, base + 400))
        self.assertEqual(self.message(transcript_path=str(log)), "")

    def test_supplement_preserves_status_header_and_existing_section(self):
        folder = self.root / ".scratch/existing"
        folder.mkdir()
        spec = folder / "spec.md"
        original = ("Status：in-progress\nScope: src\n类型: 原有类型\n"
                    "建单：原有出处\n会话: " + SESSION + "\n\n"
                    "# Matt spec\n\n## User Stories\n- 原样保留\n\n"
                    "## 验收标准\n- [ ] [我] verify\n")
        spec.write_text(original, encoding="utf-8")
        result = self.command("--new-task", "existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(spec.read_text(encoding="utf-8"), original + "\n## 进展\n")

    def test_new_task_rejects_an_existing_unsupported_status_without_rewriting(self):
        folder = self.root / ".scratch/matt"
        folder.mkdir()
        spec = folder / "spec.md"
        for status in ("Status: needs-triage", "Status：draft", "Status:"):
            with self.subTest(status=status):
                original = f"{status}\r\n\r\n# Matt spec\r\n\r\n正文  ".encode()
                spec.write_bytes(original)
                before = spec.stat()
                result = self.command("--new-task", "matt")
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                for option in ("Status", "ready-for-agent", "in-progress", "done"):
                    self.assertIn(option, result.stderr)
                self.assertEqual(spec.read_bytes(), original)
                self.assertEqual((spec.stat().st_ino, spec.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_creates_spec_in_existing_task_directory_with_issues(self):
        (self.root / ".scratch/issues-only/issues").mkdir(parents=True)
        self.assertTrue(self.create("issues-only").is_file())

    def test_cwd_uses_main_worktree_and_board_skips_placeholder_owner_check(self):
        linked = self.root / "linked"
        (linked / ".scratch").mkdir(parents=True)
        gitdir = self.root / ".git/worktrees/linked"
        gitdir.mkdir(parents=True)
        (linked / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        (gitdir / "gitdir").write_text(str(linked / ".git") + "\n", encoding="utf-8")
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        result = self.command("--new-task", "linked-task", "--kind", "功能",
                              "--cwd", str(linked))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / ".scratch/linked-task/spec.md").exists())
        self.assertFalse((linked / ".scratch/linked-task").exists())
        spec = self.root / ".scratch/linked-task/spec.md"
        text = spec.read_text(encoding="utf-8").replace(
            "Status: ready-for-agent", "Status: in-progress\n会话: " + SESSION)
        spec.write_text(text, encoding="utf-8")
        output = self.run_session({"cwd": str(linked), "session_id": SESSION})
        context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"[harness] 本会话 ID: {SESSION};开工或接手 Task 时写进它 spec 头部「会话:」行;建 Task 用 python3 .claude/hooks/session_start.py --new-task <名>", context)
        self.assertNotIn("等你的事", context)

    def test_seventh_rule_collects_each_remaining_format_problem(self):
        changes = (
            (lambda text: text.replace("目标: 已填", "目标: <一句话>"), "还留着骨架占位行"),
            (lambda text: text.replace(PROGRESS, PROGRESS + "长" * 180), "进展最后一行超过 200 字"),
            (lambda text: text + "\n".join([PROGRESS] * 30) + "\n", "进展超过 30 行"),
            (lambda text: text.replace("会话: " + SESSION, "会话: " + SESSION + "\nScope: .scratch/task"), "Scope 落在 .scratch 内"),
            (lambda text: text.replace(NOT_DOING, "- 不改 section_identity"),
             "「不做」有 1 项没写出处(owner 原话、已验证的失败或文档位置):「不改 section_identity」"),
        )
        for change, expected in changes:
            with self.subTest(expected=expected):
                self.reset_root()
                spec = self.ready_spec()
                spec.write_text(change(spec.read_text(encoding="utf-8")), encoding="utf-8")
                self.assertIn(expected, self.message())

    def test_only_harness_sections_are_required_and_arbitrary_sections_are_accepted(self):
        spec = self.ready_spec()
        text = spec.read_text(encoding="utf-8")
        text = re.sub(r"目标: 已填\n\n## 不做\n\n.*?\n\n", "", text, flags=re.S)
        spec.write_text(text, encoding="utf-8")
        self.assertEqual(re.findall(r"^## (.+)$", text, flags=re.M), ["验收", "进展"])
        self.assertEqual(self.message(), "")
        spec.write_text(text + "\n## User Stories\n\n- I can choose.\n", encoding="utf-8")
        self.assertEqual(self.message(), "")

    def test_priority_one_to_six_omits_seventh_rule(self):
        variants = (
            lambda text: text.replace("Status: in-progress", "Status: done"),
            lambda text: re.sub(r"^- \[[ x]\] \[[我你等]\].*\n", "", text, flags=re.M),
            lambda text: text.replace("- [ ] [我]", "- [x] [我]"),
            lambda text: text.replace("next: 你: 确认", "next: 我: 继续"),
            lambda text: text.replace("next: 你: 确认", "next: 等: CI"),
            lambda text: text.replace(PROGRESS, "未写球"),
        )
        for index, mutate in enumerate(variants, 1):
            with self.subTest(rule=index):
                self.reset_root()
                spec = self.ready_spec()
                text = spec.read_text(encoding="utf-8")
                text = mutate(text.replace(NOT_DOING, "- 不改 a"))
                spec.write_text(text, encoding="utf-8")
                message = self.message()
                self.assertTrue(message)
                self.assertNotIn("spec 不合模板", message)

    def test_unclaimed_written_spec_and_foreign_claim_boundaries(self):
        spec = self.ready_spec(session="")
        text = spec.read_text(encoding="utf-8").replace("会话: \n", "")
        spec.write_text(text.replace("## 验收", "## User Stories"), encoding="utf-8")
        base = 1_900_000_000_000_000_000
        self.set_mtime(spec, base + 300)
        transcript = self.transcript(*self.claude_call(
            "Edit", {"file_path": str(spec)}, base + 200, base + 400))
        self.assertIn("缺必填节: 验收", self.message(transcript_path=str(transcript)))
        self.assertEqual(self.message(), "")
        other_transcript = self.transcript(*self.claude_call(
            "Edit", {"file_path": str(spec)}, base + 200, base + 400),
            path=self.root / ".claude/other-session.jsonl")
        self.assertEqual(self.message(transcript_path=str(self.root / ".claude/current-session.jsonl")), "")
        self.assertTrue(other_transcript.is_file())
        spec.write_text(spec.read_text(encoding="utf-8").replace(
            "Status: in-progress", "Status: in-progress\n会话: other-session"), encoding="utf-8")
        self.assertEqual(self.message(transcript_path=str(transcript)), "")

    def test_multiple_problems_in_one_reminder_and_progress_boundaries(self):
        spec = self.ready_spec()
        text = spec.read_text(encoding="utf-8")
        malformed = text.replace("目标: 已填", "目标: <一句话>").replace(NOT_DOING, "- 不改 a")
        spec.write_text(malformed, encoding="utf-8")
        self.assertIn("还留着骨架占位行;「不做」有 1 项没写出处", self.message())
        length = len(PROGRESS)
        spec.write_text(text.replace(PROGRESS, PROGRESS + "字" * (200 - length)), encoding="utf-8")
        self.assertEqual(self.message(), "")
        spec.write_text(text.replace(PROGRESS, PROGRESS + "字" * (201 - length)), encoding="utf-8")
        self.assertIn("进展最后一行超过 200 字", self.message())

    def test_codex_shape_combines_multiple_tasks_and_active_stop_is_silent(self):
        first = self.ready_spec()
        second = self.create("second")
        text = first.read_text(encoding="utf-8").replace(NOT_DOING, "- 不改 a")
        first.write_text(text, encoding="utf-8")
        second.write_text(text.replace("# task", "# second"), encoding="utf-8")
        payload = {"cwd": str(self.root), "session_id": SESSION, "turn_id": "t1",
                   "stop_hook_active": False}
        output = json.loads(self.run_stop(payload))
        self.assertEqual(output["decision"], "block")
        self.assertIn("Task task 的 spec 不合模板", output["reason"])
        self.assertIn("Task second 的 spec 不合模板", output["reason"])
        self.assertEqual(self.run_stop({**payload, "stop_hook_active": True}), "")

    def test_unclaimed_spec_without_either_header_is_not_checked_even_if_edited(self):
        spec = self.ready_spec(session="")
        text = spec.read_text(encoding="utf-8").replace("建单: 已填\n", "")
        spec.write_text(text.replace("## 验收", "## User Stories") + "\n## 额外\n", encoding="utf-8")
        base = 1_900_000_000_000_000_000
        self.set_mtime(spec, base + 300)
        transcript = self.transcript(*self.claude_call(
            "Edit", {"file_path": str(spec)}, base + 200, base + 400))
        self.assertEqual(self.message(transcript_path=str(transcript)), "")

    def test_new_task_refuses_symlinked_scratch(self):
        scratch = self.root / ".scratch"
        target = self.root / "elsewhere"
        target.mkdir()
        for path in sorted(scratch.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        scratch.rmdir()
        scratch.symlink_to(target)
        result = self.command("--new-task", "linked", "--kind", "记录")
        self.assertEqual(result.returncode, 1)
        self.assertFalse((target / "linked").exists())

    def test_real_check_wrapped_in_tags_still_counts(self):
        spec = self.ready_spec()
        text = spec.read_text(encoding="utf-8").replace(
            "- [ ] [我] 已填",
            "- [x] [我] 已填\n- [ ] [我] <button>提交</button> 点击后应出现 <dialog>成功</dialog>",
        )
        spec.write_text(text, encoding="utf-8")
        self.assertNotIn("已全部勾上", self.message())

    def test_only_edit_tools_on_the_exact_path_attribute_an_unclaimed_spec(self):
        first = self.create("first")
        second = self.create("second")
        for spec in (first, second):
            text = re.sub(r"<[^<>]+>", "已填", spec.read_text(encoding="utf-8"))
            spec.write_text(text.replace("## 验收", "## User Stories"), encoding="utf-8")
        base = 1_900_000_000_000_000_000
        self.set_mtime(first, base + 300)
        self.set_mtime(second, base + 300)
        reading = self.transcript(*self.claude_call(
            "Bash", {"command": f"cat {first}"}, base + 200, base + 400))
        self.assertEqual(self.message(transcript_path=str(reading)), "")
        editing = self.transcript(*self.claude_call(
            "Edit", {"file_path": str(second)}, base + 200, base + 400))
        message = self.message(transcript_path=str(editing))
        self.assertIn("Task second 的 spec 不合模板", message)
        self.assertNotIn("Task first", message)

    def test_read_task_still_returns_the_legacy_kind(self):
        spec = self.ready_spec(kind="功能")
        text = spec.read_text(encoding="utf-8").replace("类型: 功能", "类型 ： 功能")
        spec.write_text(text.replace("建单: 已填\n", ""), encoding="utf-8")
        from importlib.util import module_from_spec, spec_from_file_location
        module_spec = spec_from_file_location("session_start_for_kind", SESSION_START)
        module = module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
        self.assertEqual(module.read_task(spec, self.root)["kind"], "功能")
        self.assertEqual(self.message(), "")

    def test_unclaimed_spec_with_spaced_type_header_is_checked_when_edited(self):
        spec = self.ready_spec(kind="功能", session="")
        text = spec.read_text(encoding="utf-8").replace("建单: 已填\n", "").replace("类型: 功能", "类型 : 功能")
        spec.write_text(text.replace("## 验收", "## User Stories"), encoding="utf-8")
        base = 1_900_000_000_000_000_000
        self.set_mtime(spec, base + 300)
        transcript = self.transcript(*self.claude_call(
            "Edit", {"file_path": str(spec)}, base + 200, base + 400))
        self.assertIn("缺必填节: 验收", self.message(transcript_path=str(transcript)))

    def test_not_doing_items_need_a_loosely_read_source(self):
        sourced = (
            "- 不改 section_identity(出处:owner 10-22 定)",
            "- 不改 section_identity(Owner 原话)",
            "- 不改 section_identity:「先不动它」",
            "- 不改 section_identity(已验证:改了挂 12 个测试)",
            "- 不改 section_identity(见 docs/rules/core-judgments.md)",
            "- 不改 section_identity(见 notes.md)",
            "- 不改 section_identity(https://example.com/issues/1)",
            "- 不改 section_identity\n  出处:owner 当面确认",
            "- 不改 section_identity(10-23 实测)",
            "- 不改 section_identity(cccce52 的理由)",
            "- 不改 section_identity(见记忆 no-unrequested-guard-rules)",
            "- 不改 section_identity(出处:design-C 不做项)",
            "- 不改 section_identity。出处：总设计定稿。",
            "无",
            "- 无",
        )
        for item in sourced:
            with self.subTest(item=item):
                self.reset_root()
                spec = self.ready_spec()
                spec.write_text(spec.read_text(encoding="utf-8").replace(NOT_DOING, item), encoding="utf-8")
                self.assertEqual(self.message(), "")
        for item, expected in (
            ("- 不改 listing_traits.section_identity(我判断修不了)",
             "「不做」有 1 项没写出处(owner 原话、已验证的失败或文档位置):「不改 listing_traits.section_iden」"),
            ("- 不改 a\n- 已验证:不改 b\n- 不改 c\n  理由:太大",
             "「不做」有 2 项没写出处(owner 原话、已验证的失败或文档位置):「不改 a」、「不改 c 理由:太大」"),
            ("- 不改 a(出处:我推的)\n- 不改 b(20261025)\n- 不改 c(出处:<待补>)",
             "「不做」有 3 项没写出处"),
        ):
            with self.subTest(item=item):
                self.reset_root()
                spec = self.ready_spec()
                spec.write_text(spec.read_text(encoding="utf-8").replace(NOT_DOING, item), encoding="utf-8")
                self.assertIn(expected, self.message())
    def test_a_huge_unsourced_item_is_checked_fast_and_keeps_other_problems(self):
        import time
        spec = self.ready_spec()
        text = spec.read_text(encoding="utf-8").replace(NOT_DOING, "- 不改 " + "a" * 64000)
        spec.write_text(text.replace("目标: 已填", "目标: <一句话>"), encoding="utf-8")
        started = time.monotonic()
        message = self.message()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("还留着骨架占位行", message)
        self.assertIn("「不做」有 1 项没写出处", message)

    def test_echoed_items_escape_control_characters(self):
        spec = self.ready_spec()
        spec.write_text(spec.read_text(encoding="utf-8").replace(NOT_DOING, "- 不改 \x1b[31m红\x1b[0m"),
                        encoding="utf-8")
        message = self.message()
        self.assertIn("「不改 \\x1b[31m红\\x1b[0m」", message)
        self.assertNotIn("\x1b", message)
