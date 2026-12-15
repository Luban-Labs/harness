#!/usr/bin/env python3
"""Project-level monotonic ratchet guard (zero third-party dependencies, Python 3.9+).

Commands:
  python3 .claude/hooks/ratchet_guard.py init [dir]
  python3 .claude/hooks/ratchet_guard.py check [--config .guard/ratchet.json] [--base <git-ref>] [--block-escape-hatches] [--allow-missing-config]
  python3 .claude/hooks/ratchet_guard.py shrink [--config .guard/ratchet.json] [--write]

Also exposes `reminder(cwd, root)` for fail-open Stop hook integration in stop_guard.py.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tokenize
from typing import Any

sys.dont_write_bytecode = True

DEFAULT_CONFIG_REL = ".guard/ratchet.json"
DEFAULT_SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".scratch",
})
MAX_FILES_PER_SCAN = 20000
MAX_FILE_BYTES = 2 * 1024 * 1024

GUARD_ALLOW_MARKER = "guard-allow:"
BASELINE_META_KEYS = frozenset({"updated_at", "generated_at", "timestamp", "description", "note", "_comment", "reason"})
CODE_EXTS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java"})
PY_EXTS = frozenset({".py"})
JS_TS_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
SKIP_DIFF_PARTS = ("/generated/", "/node_modules/", "/.venv/", "/venv/", "/dist/", "/build/")
SELF_EXEMPT_NAMES = frozenset({"ratchet_guard.py", "guardrails_check.py", "test_ratchet_guard.py"})

PY_COMMENT_ESCAPE_RE = re.compile(r"#\s*(?:noqa\b|type:\s*ignore\b|pylint:\s*disable\b)", re.IGNORECASE)
PY_INVARIANT_SKIP_RE = re.compile(r"\bpytest\.(?:mark\.(?:skip|skipif|xfail)|skip)\b")
JS_COMMENT_ESCAPE_RE = re.compile(
    r"(?://|/\*)\s*(?:@ts-(?:ignore|expect-error|nocheck)\b|eslint-disable\b|biome-ignore\b)",
    re.IGNORECASE,
)
JS_AS_ANY_RE = re.compile(r"\bas\s+any\b")
RUST_ALLOW_ALL_RE = re.compile(r"#!?\[\s*allow\(\s*warnings\s*\)\s*\]")
ASSERTION_RE = re.compile(r"(?:^\s*assert\b|\bassert\.\w+\(|\bexpect\()", re.MULTILINE)
TRIVIAL_ASSERTION_RE = re.compile(
    r"^\s*(?:assert\s+(?:True|1|not\s+False)(?:\s*,|\s*#|\s*$)|expect\(\s*true\s*\)\.toBe\(\s*true\s*\))",
    re.IGNORECASE,
)

STARTER_CONFIG = {
    "version": 1,
    "rules": [],
}

INVARIANTS_README = """# Protected Invariant Tests (`tests/invariants/`)

Place architecture, migration-ratchet, and single-source-of-truth guard tests here.

Rules:
- Never weaken assertions, skip tests, or expand `baseline` allowlists just to turn CI green.
- Fix the offending production code instead; if a real business contract changed, get explicit owner or independent reviewer sign-off first.
- Run `python3 .claude/hooks/ratchet_guard.py shrink --write` whenever legacy debt is removed so baselines only move downward.
"""


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Convert a POSIX glob with `**` support into a compiled fullmatch regex."""
    pat = pattern.replace("\\", "/").lstrip("/")
    while pat.startswith("./"):
        pat = pat[2:]
    i = 0
    n = len(pat)
    out = ["^"]
    while i < n:
        c = pat[i]
        if c == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in ("!", "^"):
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
            else:
                stuff = pat[i + 1 : j].replace("\\", "\\\\")
                if stuff.startswith("!"):
                    stuff = "^" + stuff[1:]
                out.append(f"[{stuff}]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _matches_any(rel_posix: str, patterns: list[re.Pattern[str]]) -> bool:
    return any(p.match(rel_posix) for p in patterns)


def _strip_python_comments(text: str) -> list[str]:
    """Return lines with Python comment text blanked out while preserving line numbers."""
    lines = text.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError):
        return [line.split("#", 1)[0] if line.lstrip().startswith("#") else line for line in lines]
    mutable = [list(line) for line in lines]
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            row, start_col = tok.start
            _, end_col = tok.end
            idx = row - 1
            if 0 <= idx < len(mutable):
                for col in range(start_col, min(end_col, len(mutable[idx]))):
                    mutable[idx][col] = " "
    return ["".join(chars) for chars in mutable]


def _strip_c_style_comments(text: str) -> list[str]:
    """Strip // and /* ... */ comments outside string/template literals while preserving line count."""
    out: list[str] = []
    i = 0
    n = len(text)
    state = "normal"  # normal | single | double | backtick | line_comment | block_comment
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "normal":
            if ch == "/" and nxt == "/":
                state = "line_comment"
                i += 2
                continue
            if ch == "/" and nxt == "*":
                state = "block_comment"
                i += 2
                continue
            if ch == "'":
                state = "single"
            elif ch == '"':
                state = "double"
            elif ch == "`":
                state = "backtick"
            out.append(ch)
            i += 1
        elif state in ("single", "double"):
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            out.append(ch)
            if (state == "single" and ch == "'") or (state == "double" and ch == '"') or ch == "\n":
                state = "normal"
            i += 1
        elif state == "backtick":
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            out.append(ch)
            if ch == "`":
                state = "normal"
            i += 1
        elif state == "line_comment":
            if ch == "\n":
                out.append("\n")
                state = "normal"
            i += 1
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                out.append(" ")
                state = "normal"
                i += 2
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
    return "".join(out).splitlines()


def _scan_lines(path: Path, text: str, ignore_comments: bool) -> list[str]:
    if not ignore_comments:
        return text.splitlines()
    ext = path.suffix.lower()
    if ext == ".py":
        return _strip_python_comments(text)
    if ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".c", ".cpp", ".h"}:
        return _strip_c_style_comments(text)
    lines = text.splitlines()
    if ext in {".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml"}:
        return ["" if line.lstrip().startswith("#") else line for line in lines]
    return lines


def _iter_repo_files(root: Path, only_files: set[str] | None = None) -> tuple[list[tuple[str, Path]], bool]:
    if only_files is not None:
        results: list[tuple[str, Path]] = []
        for rel in sorted(only_files):
            fp = root / rel
            if fp.is_symlink() or not fp.is_file():
                continue
            results.append((rel, fp))
        return results, False

    results = []
    count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in DEFAULT_SKIP_DIRS and not (dp / d).is_symlink()
        )
        for fname in sorted(filenames):
            count += 1
            if count > MAX_FILES_PER_SCAN:
                return results, True
            fp = dp / fname
            if fp.is_symlink():
                continue
            rel = fp.relative_to(root).as_posix()
            results.append((rel, fp))
    return results, False


def _rule_kind(rule: dict[str, Any]) -> str:
    raw = rule.get("kind")
    return str(raw) if isinstance(raw, str) and raw else "regex"


def _rule_max_lines(rule: dict[str, Any]) -> int | None:
    raw = rule.get("max_lines")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return None


def _evaluate_rule(
    root: Path,
    files: list[tuple[str, Path]],
    rule: dict[str, Any],
) -> tuple[dict[str, list[int]], list[str], set[str]]:
    rule_id = str(rule.get("id") or "<unnamed>")
    kind = _rule_kind(rule)
    if kind not in ("regex", "code_lines"):
        return {}, [f"[{rule_id}] 不支持的规则类型 kind={kind!r}"], set()

    regex: re.Pattern[str] | None = None
    if kind == "regex":
        raw_pattern = rule.get("pattern")
        if not isinstance(raw_pattern, str) or not raw_pattern:
            return {}, [f"[{rule_id}] 缺少合法的 pattern"], set()
        flags = 0 if rule.get("case_sensitive", True) else re.IGNORECASE
        try:
            regex = re.compile(raw_pattern, flags)
        except re.error as exc:
            return {}, [f"[{rule_id}] 正则无效: {exc}"], set()
    else:
        if _rule_max_lines(rule) is None:
            return {}, [f"[{rule_id}] code_lines 规则缺少非负整数 max_lines"], set()

    includes = [_glob_to_regex(p) for p in (rule.get("include") or ["**/*"]) if isinstance(p, str)]
    excludes = [_glob_to_regex(p) for p in (rule.get("exclude") or []) if isinstance(p, str)]
    ignore_comments = bool(rule.get("ignore_comments", True))

    hits: dict[str, list[int]] = {}
    skipped: set[str] = set()
    for rel, fp in files:
        if includes and not _matches_any(rel, includes):
            continue
        if excludes and _matches_any(rel, excludes):
            continue
        try:
            if fp.stat().st_size > MAX_FILE_BYTES:
                skipped.add(rel)
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            skipped.add(rel)
            continue
        lines = _scan_lines(fp, text, ignore_comments)
        matched_lines: list[int] = []
        if kind == "code_lines":
            for lineno, line in enumerate(lines, start=1):
                if line.strip():
                    matched_lines.append(lineno)
        else:
            assert regex is not None
            for lineno, line in enumerate(lines, start=1):
                for _ in regex.finditer(line):
                    matched_lines.append(lineno)
        if matched_lines:
            hits[rel] = matched_lines
    return hits, [], skipped


def check_baseline_tamper(
    old_config: dict[str, Any],
    new_config: dict[str, Any],
) -> list[str]:
    """Return violations if any rule/protected_path was deleted or any ceiling increased."""
    violations: list[str] = []
    old_rules = {
        str(r.get("id")): r
        for r in (old_config.get("rules") or [])
        if isinstance(r, dict) and r.get("id")
    }
    new_rules = {
        str(r.get("id")): r
        for r in (new_config.get("rules") or [])
        if isinstance(r, dict) and r.get("id")
    }
    for rule_id, old_rule in sorted(old_rules.items()):
        if rule_id not in new_rules:
            violations.append(f"基线防篡改：规则 `{rule_id}` 被私自删除")
            continue
        new_rule = new_rules[rule_id]
        old_kind = _rule_kind(old_rule)
        new_kind = _rule_kind(new_rule)
        if old_kind != new_kind:
            violations.append(f"基线防篡改：规则 `{rule_id}` 类型被篡改 ({old_kind} -> {new_kind})")
            continue
        if old_kind == "regex" and old_rule.get("pattern") != new_rule.get("pattern"):
            violations.append(f"基线防篡改：规则 `{rule_id}` 的 pattern 被私自修改")
        old_includes = {str(x) for x in (old_rule.get("include") or ["**/*"]) if isinstance(x, str)}
        new_includes = {str(x) for x in (new_rule.get("include") or ["**/*"]) if isinstance(x, str)}
        removed_inc = sorted(old_includes - new_includes)
        if removed_inc:
            violations.append(
                f"基线防篡改：规则 `{rule_id}` 的 include 范围被缩减（移除: {', '.join(removed_inc[:3])}）"
            )
        old_excludes = {str(x) for x in (old_rule.get("exclude") or []) if isinstance(x, str)}
        new_excludes = {str(x) for x in (new_rule.get("exclude") or []) if isinstance(x, str)}
        added_exc = sorted(new_excludes - old_excludes)
        if added_exc:
            violations.append(
                f"基线防篡改：规则 `{rule_id}` 新增了 exclude 豁免（新增: {', '.join(added_exc[:3])}）"
            )
        default_old = 0
        if old_kind == "code_lines":
            old_max = _rule_max_lines(old_rule)
            new_max = _rule_max_lines(new_rule)
            if old_max is not None:
                default_old = old_max
                if new_max is not None and new_max > old_max:
                    violations.append(
                        f"基线防篡改：规则 `{rule_id}` 的 max_lines 被扩大 ({old_max} -> {new_max})"
                    )
        old_base = old_rule.get("baseline") if isinstance(old_rule.get("baseline"), dict) else {}
        new_base = new_rule.get("baseline") if isinstance(new_rule.get("baseline"), dict) else {}
        for rel, raw_new in sorted(new_base.items()):
            if not isinstance(raw_new, int) or isinstance(raw_new, bool):
                continue
            raw_old = old_base.get(rel, default_old)
            old_val = raw_old if isinstance(raw_old, int) and not isinstance(raw_old, bool) else default_old
            if raw_new > old_val:
                violations.append(
                    f"基线防篡改：规则 `{rule_id}` 文件 `{rel}` 允许上限被扩大 ({old_val} -> {raw_new})"
                )

    old_prot_raw = old_config.get("protected_paths")
    new_prot_raw = new_config.get("protected_paths")
    old_prot = {
        str(p.get("id")): p
        for p in (old_prot_raw if isinstance(old_prot_raw, list) else [])
        if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("id").strip()
    }
    new_prot = {
        str(p.get("id")): p
        for p in (new_prot_raw if isinstance(new_prot_raw, list) else [])
        if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("id").strip()
    }
    for pid, old_p in sorted(old_prot.items()):
        if pid not in new_prot:
            violations.append(f"基线防篡改：红线规则 `{pid}` 被私自删除")
            continue
        new_p = new_prot[pid]
        for field in ("branches", "paths"):
            old_items = {str(x) for x in (old_p.get(field) or []) if isinstance(x, str)}
            new_items = {str(x) for x in (new_p.get(field) or []) if isinstance(x, str)}
            removed = sorted(old_items - new_items)
            if removed:
                violations.append(
                    f"基线防篡改：红线规则 `{pid}` 的 {field} 被缩减（移除: {', '.join(removed[:3])}）"
                )
    return violations


def _run_git(root: Path, args: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "--no-pager", *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _run_git_checked(
    root: Path,
    args: list[str],
    *,
    strict: bool,
    label: str,
) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
    proc = _run_git(root, args)
    if proc is None:
        if strict:
            return None, f"Git 检查失败（{label} 超时或无法执行），门禁按 fail-closed 拒绝放行"
        return None, None
    if proc.returncode != 0:
        if strict:
            detail = (proc.stderr or "").strip().splitlines()[:1]
            suffix = f": {detail[0][:100]}" if detail else ""
            return None, f"Git 检查失败（{label} 退出码 {proc.returncode}{suffix}），门禁按 fail-closed 拒绝放行"
        return None, None
    return proc, None


def _git_show_text_checked(
    root: Path,
    ref: str,
    rel_posix: str,
    *,
    strict: bool = False,
) -> tuple[str | None, str | None]:
    proc = _run_git(root, ["show", f"{ref}:{rel_posix}"])
    if proc is None:
        if strict:
            return None, f"Git 读取基准文件失败（{ref}:{rel_posix} 超时或无法执行），门禁按 fail-closed 拒绝放行"
        return None, None
    if proc.returncode != 0:
        # Exit 128 on a verified commit ref means the path did not exist at that ref.
        if proc.returncode == 128:
            return None, None
        if strict:
            return None, f"Git 读取基准文件失败（{ref}:{rel_posix} 退出码 {proc.returncode}），门禁按 fail-closed 拒绝放行"
        return None, None
    return proc.stdout, None


def _git_show_text(root: Path, ref: str, rel_posix: str) -> str | None:
    text, _ = _git_show_text_checked(root, ref, rel_posix, strict=False)
    return text


def _git_show_json(root: Path, ref: str, config_rel: str) -> dict[str, Any] | None:
    raw = _git_show_text(root, ref, config_rel)
    if not raw or not raw.strip():
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _is_baseline_json(rel_posix: str) -> bool:
    name = Path(rel_posix).name.lower()
    return name.endswith(".json") and "baseline" in name


def _is_invariants_code_file(rel_posix: str) -> bool:
    norm = "/" + rel_posix.replace("\\", "/").lstrip("/")
    if "/tests/invariants/" not in norm:
        return False
    return Path(norm).suffix.lower() in CODE_EXTS


def _is_invariants_any_file(rel_posix: str) -> bool:
    norm = "/" + rel_posix.replace("\\", "/").lstrip("/")
    return "/tests/invariants/" in norm


def _is_skipped_diff_path(rel_posix: str) -> bool:
    norm = "/" + rel_posix.replace("\\", "/").lstrip("/")
    name = Path(norm).name
    if name in SELF_EXEMPT_NAMES:
        return True
    if any(part in norm for part in SKIP_DIFF_PARTS):
        return True
    if norm.endswith(".d.ts") or ".min." in name:
        return True
    return False


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _diff_baseline_growth(old: Any, new: Any, path: str = "") -> list[str]:
    added: list[str] = []
    if isinstance(old, dict) and isinstance(new, dict):
        for k, v in new.items():
            sub = f"{path}.{k}" if path else str(k)
            if k not in old:
                if k in BASELINE_META_KEYS:
                    continue
                if _is_number(v) and v <= 0:
                    continue
                if isinstance(v, (list, dict)) and len(v) == 0:
                    continue
                added.append(f"+{sub}")
            else:
                added.extend(_diff_baseline_growth(old[k], v, sub))
    elif _is_number(old) and _is_number(new):
        if new > old:
            added.append(f"{path}: {old} -> {new}")
    elif isinstance(old, list) and isinstance(new, list):
        old_counts: dict[str, int] = {}
        for item in old:
            key = json.dumps(item, sort_keys=True, ensure_ascii=False)
            old_counts[key] = old_counts.get(key, 0) + 1
        for item in new:
            key = json.dumps(item, sort_keys=True, ensure_ascii=False)
            if old_counts.get(key, 0) > 0:
                old_counts[key] -= 1
            else:
                added.append(f"{path}[]+{key}")
    elif isinstance(old, bool) and isinstance(new, bool):
        if not old and new:
            added.append(f"{path}: false -> true")
    elif old != new:
        leaf = path.rsplit(".", 1)[-1] if path else ""
        if leaf not in BASELINE_META_KEYS:
            added.append(f"{path}: {json.dumps(old, ensure_ascii=False)} -> {json.dumps(new, ensure_ascii=False)}")
    return added


def _parse_diff_lines_by_file(unified_diff: str) -> dict[str, tuple[list[str], list[str]]]:
    by_file: dict[str, tuple[list[str], list[str]]] = {}
    current = ""
    for line in unified_diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            by_file.setdefault(current, ([], []))
        elif line.startswith("+++ "):
            current = ""
        elif current and line.startswith("+") and not line.startswith("+++"):
            by_file[current][0].append(line[1:])
        elif current and line.startswith("-") and not line.startswith("---"):
            by_file[current][1].append(line[1:])
    return by_file


def _parse_added_lines_by_file(unified_diff: str) -> dict[str, list[str]]:
    return {rel: pair[0] for rel, pair in _parse_diff_lines_by_file(unified_diff).items()}


def _py_comment_text(line: str) -> str:
    try:
        tokens = tokenize.generate_tokens(io.StringIO(line).readline)
        return " ".join(tok.string for tok in tokens if tok.type == tokenize.COMMENT)
    except (tokenize.TokenError, IndentationError):
        idx = line.find("#")
        if idx == -1:
            return ""
        prefix = line[:idx]
        if prefix.count('"') % 2 == 0 and prefix.count("'") % 2 == 0:
            return line[idx:]
        return ""


def _strip_js_strings(line: str) -> str:
    return re.sub(r"""(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`)""", '""', line)


def _count_assertions(text: str) -> int:
    return len(ASSERTION_RE.findall(text))


def check_invariants_tamper(
    root: Path,
    ref: str,
    *,
    strict_git: bool = True,
    only_files: set[str] | None = None,
) -> list[str]:
    """Block unauthorized deletion/weakening of tests/invariants/ and *baseline*.json vs git ref."""
    ref_ok, ref_err = _run_git_checked(root, ["rev-parse", "--verify", f"{ref}^{{commit}}"], strict=strict_git, label=f"rev-parse {ref}")
    if ref_err:
        return [ref_err]
    if ref_ok is None:
        return []

    violations: list[str] = []

    del_proc, del_err = _run_git_checked(
        root,
        ["diff", "--name-only", "--no-renames", "--diff-filter=D", ref],
        strict=strict_git,
        label=f"diff --diff-filter=D {ref}",
    )
    if del_err:
        return [del_err]
    if del_proc:
        for rel in del_proc.stdout.splitlines():
            rel = rel.strip()
            if not rel or _is_skipped_diff_path(rel):
                continue
            if only_files is not None and rel not in only_files:
                continue
            if _is_invariants_any_file(rel) or _is_baseline_json(rel):
                violations.append(f"不变量防篡改：禁止私自删除受保护文件 `{rel}`")

    diff_proc, diff_err = _run_git_checked(
        root,
        ["diff", "--unified=0", "--no-color", "--no-renames", "--diff-filter=AM", ref],
        strict=strict_git,
        label=f"diff --diff-filter=AM {ref}",
    )
    if diff_err:
        violations.append(diff_err)
        return violations
    if diff_proc and diff_proc.stdout.strip():
        diff_by_file = _parse_diff_lines_by_file(diff_proc.stdout)
        for rel, (added_lines, removed_lines) in sorted(diff_by_file.items()):
            if _is_skipped_diff_path(rel):
                continue
            if only_files is not None and rel not in only_files:
                continue
            full = root / rel
            if _is_invariants_code_file(rel):
                old_text, show_err = _git_show_text_checked(root, ref, rel, strict=strict_git)
                if show_err:
                    violations.append(show_err)
                    continue
                if old_text is not None and full.is_file():
                    try:
                        new_text = full.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        new_text = None
                    if new_text is not None:
                        old_cnt = _count_assertions(old_text)
                        new_cnt = _count_assertions(new_text)
                        if new_cnt < old_cnt:
                            violations.append(
                                f"不变量防篡改：`{rel}` 断言数被削减 ({old_cnt} -> {new_cnt})"
                            )
                added_stripped = {a.strip() for a in added_lines}
                for raw in added_lines:
                    stripped = raw.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    if Path(rel).suffix.lower() in PY_EXTS and GUARD_ALLOW_MARKER not in raw and PY_INVARIANT_SKIP_RE.search(raw):
                        violations.append(
                            f"不变量防篡改：`{rel}` 禁止新增跳过标记（{stripped[:80]}）"
                        )
                    if TRIVIAL_ASSERTION_RE.search(raw):
                        violations.append(
                            f"不变量防篡改：`{rel}` 禁止新增恒真占位断言（{stripped[:80]}）"
                        )
                for rem in removed_lines:
                    rem_s = rem.strip()
                    if not rem_s or rem_s.startswith("#"):
                        continue
                    if ASSERTION_RE.search(rem) and rem_s not in added_stripped:
                        violations.append(
                            f"不变量防篡改：`{rel}` 修改或削弱了已有断言（{rem_s[:80]}）；"
                            "确属契约变更请经独立审批后设 ALLOW_GUARD_CHANGE=1"
                        )
                        break
            elif _is_baseline_json(rel):
                old_text, show_err = _git_show_text_checked(root, ref, rel, strict=strict_git)
                if show_err:
                    violations.append(show_err)
                    continue
                if old_text is not None and full.is_file():
                    try:
                        old_obj = json.loads(old_text)
                        new_obj = json.loads(full.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
                    growth = _diff_baseline_growth(old_obj, new_obj)
                    if growth:
                        preview = ", ".join(growth[:3]) + (f" 等 {len(growth)} 项" if len(growth) > 3 else "")
                        violations.append(
                            f"基线防篡改：`{rel}` 允许上限被扩大（{preview}）"
                        )

    return violations


def check_escape_hatches_diff(
    root: Path,
    ref: str,
    *,
    strict_git: bool = True,
    only_files: set[str] | None = None,
) -> list[str]:
    """Block newly added lint/type escape hatches vs git ref unless annotated with `guard-allow:`."""
    ref_ok, ref_err = _run_git_checked(root, ["rev-parse", "--verify", f"{ref}^{{commit}}"], strict=strict_git, label=f"rev-parse {ref}")
    if ref_err:
        return [ref_err]
    if ref_ok is None:
        return []

    added_by_file: dict[str, list[str]] = {}
    diff_proc, diff_err = _run_git_checked(
        root,
        ["diff", "--unified=0", "--no-color", "--no-renames", "--diff-filter=ACMR", ref],
        strict=strict_git,
        label=f"diff --diff-filter=ACMR {ref}",
    )
    if diff_err:
        return [diff_err]
    if diff_proc and diff_proc.stdout.strip():
        added_by_file.update(_parse_added_lines_by_file(diff_proc.stdout))

    untracked, unt_err = _run_git_checked(
        root,
        ["ls-files", "--others", "--exclude-standard"],
        strict=strict_git,
        label="ls-files --others",
    )
    if unt_err:
        return [unt_err]
    if untracked:
        for rel in untracked.stdout.splitlines()[:100]:
            rel = rel.strip()
            if not rel or rel in added_by_file or _is_skipped_diff_path(rel):
                continue
            if only_files is not None and rel not in only_files:
                continue
            if Path(rel).suffix.lower() not in CODE_EXTS:
                continue
            fp = root / rel
            try:
                if fp.is_file() and fp.stat().st_size <= MAX_FILE_BYTES:
                    added_by_file[rel] = fp.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue

    violations: list[str] = []
    for rel, lines in sorted(added_by_file.items()):
        if _is_skipped_diff_path(rel):
            continue
        if only_files is not None and rel not in only_files:
            continue
        ext = Path(rel).suffix.lower()
        if ext not in CODE_EXTS:
            continue
        for raw in lines:
            if GUARD_ALLOW_MARKER in raw:
                continue
            stripped = raw.strip()
            if not stripped:
                continue
            if ext in PY_EXTS:
                comment = _py_comment_text(raw)
                if comment and PY_COMMENT_ESCAPE_RE.search(comment):
                    violations.append(
                        f"逃生舱拦截：`{rel}` 禁止新增 Python 屏蔽注释（{comment.strip()[:80]}；确需豁免请附 # {GUARD_ALLOW_MARKER} <原因>）"
                    )
            elif ext in JS_TS_EXTS:
                if JS_COMMENT_ESCAPE_RE.search(raw):
                    violations.append(
                        f"逃生舱拦截：`{rel}` 禁止新增 TS/Lint 屏蔽注释（{stripped[:80]}；确需豁免请附 // {GUARD_ALLOW_MARKER} <原因>）"
                    )
                code_part = _strip_js_strings(raw.split("//", 1)[0])
                if JS_AS_ANY_RE.search(code_part):
                    violations.append(
                        f"逃生舱拦截：`{rel}` 禁止新增 `as any`（{stripped[:80]}；确需豁免请附 // {GUARD_ALLOW_MARKER} <原因>）"
                    )
            elif ext == ".rs":
                if RUST_ALLOW_ALL_RE.search(raw):
                    violations.append(
                        f"逃生舱拦截：`{rel}` 禁止新增全量忽略告警属性（{stripped[:80]}）"
                    )
    return violations


def _current_branch(root: Path, branch_override: str | None = None) -> str:
    """Resolve current branch name across local worktrees and GitHub Actions detached checkouts."""
    if branch_override:
        return branch_override.strip()
    head_ref = os.environ.get("GITHUB_HEAD_REF", "").strip()
    if head_ref:
        return head_ref
    gh_ref = os.environ.get("GITHUB_REF", "").strip()
    gh_name = os.environ.get("GITHUB_REF_NAME", "").strip()
    if gh_ref.startswith("refs/heads/") and gh_name:
        return gh_name
    proc = _run_git(root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if proc and proc.returncode == 0:
        return proc.stdout.strip()
    return ""


def _resolve_effective_base(root: Path, base_ref: str | None) -> tuple[str | None, str | None]:
    """Resolve effective comparison commit (merge-base for branch diffs).

    When `base_ref` is explicitly provided and cannot be resolved, returns an error message
    instead of silently skipping git-backed protections.
    """
    if base_ref:
        ref_ok = _run_git(root, ["rev-parse", "--verify", f"{base_ref}^{{commit}}"])
        if ref_ok is None or ref_ok.returncode != 0 or not ref_ok.stdout.strip():
            return None, f"无法解析基准提交 `--base {base_ref}`（请确认提交存在或仓库包含足够历史）"
        target_sha = ref_ok.stdout.strip()
        head_ok = _run_git(root, ["rev-parse", "--verify", "HEAD"])
        if head_ok and head_ok.returncode == 0 and head_ok.stdout.strip():
            mb = _run_git(root, ["merge-base", target_sha, head_ok.stdout.strip()])
            if mb and mb.returncode == 0 and mb.stdout.strip():
                return mb.stdout.strip(), None
        return target_sha, None

    head_ok = _run_git(root, ["rev-parse", "--verify", "HEAD"])
    if head_ok is None or head_ok.returncode != 0 or not head_ok.stdout.strip():
        return None, None
    head_sha = head_ok.stdout.strip()

    cur_branch = _current_branch(root)
    if cur_branch in ("main", "master"):
        candidates = (f"origin/{cur_branch}",)
    else:
        candidates = ("main", "origin/main", "master", "origin/master")

    best_mb: str | None = None
    best_dist: int | None = None
    for candidate in candidates:
        mb = _run_git(root, ["merge-base", candidate, head_sha])
        if not (mb and mb.returncode == 0 and mb.stdout.strip()):
            continue
        base_sha = mb.stdout.strip()
        if base_sha == head_sha:
            dist = 0
        else:
            cnt = _run_git(root, ["rev-list", "--count", f"{base_sha}..{head_sha}"])
            if not (cnt and cnt.returncode == 0 and cnt.stdout.strip().isdigit()):
                continue
            dist = int(cnt.stdout.strip())
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best_mb = base_sha
    return (best_mb or head_sha), None


def _changed_files_for_branch(
    root: Path,
    effective_ref: str | None,
    *,
    strict_git: bool = True,
) -> tuple[list[str], list[str]]:
    """Collect changed/added/deleted paths across branch commits, staged index, working tree, and untracked files."""
    changed: set[str] = set()
    errors: list[str] = []

    def _collect_diff(args: list[str], label: str) -> None:
        proc, err = _run_git_checked(root, ["diff", "--name-only", "-z", "--no-renames", *args], strict=strict_git, label=label)
        if err:
            errors.append(err)
            return
        if proc:
            for item in proc.stdout.split("\0"):
                if item:
                    changed.add(item)

    if effective_ref:
        # Working tree vs effective_ref AND staged index vs effective_ref (catches staged edits masked by worktree revert).
        _collect_diff([effective_ref], f"diff {effective_ref}")
        _collect_diff(["--cached", effective_ref], f"diff --cached {effective_ref}")
        # Also check staged vs HEAD directly so staged changes are never missed.
        _collect_diff(["--cached"], "diff --cached")

    untracked, unt_err = _run_git_checked(
        root,
        ["ls-files", "--others", "--exclude-standard", "-z"],
        strict=strict_git and effective_ref is not None,
        label="ls-files --others",
    )
    if unt_err:
        errors.append(unt_err)
    elif untracked:
        for item in untracked.stdout.split("\0"):
            if item:
                changed.add(item)
    return sorted(changed), errors


def _parse_protected_paths(
    config: dict[str, Any],
) -> tuple[list[tuple[str, list[re.Pattern[str]], list[re.Pattern[str]], str]], list[str]]:
    """Validate and compile `protected_paths` entries regardless of ALLOW_GUARD_CHANGE."""
    if "protected_paths" not in config:
        return [], []
    raw_rules = config.get("protected_paths")
    if not isinstance(raw_rules, list):
        return [], ["红线配置格式错误：`protected_paths` 必须是数组"]
    if not raw_rules:
        return [], []

    errors: list[str] = []
    seen_ids: set[str] = set()
    parsed: list[tuple[str, list[re.Pattern[str]], list[re.Pattern[str]], str]] = []
    for idx, entry in enumerate(raw_rules):
        if not isinstance(entry, dict):
            errors.append(f"红线配置格式错误：protected_paths[{idx}] 必须是对象")
            continue
        raw_id = entry.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            errors.append(f"红线配置格式错误：protected_paths[{idx}] 缺少非空字符串 id")
            continue
        pid = raw_id.strip()
        if pid in seen_ids:
            errors.append(f"红线配置格式错误：红线规则 id `{pid}` 重复")
            continue
        seen_ids.add(pid)
        branch_pats = [_glob_to_regex(p) for p in (entry.get("branches") or []) if isinstance(p, str) and p]
        path_pats = [_glob_to_regex(p) for p in (entry.get("paths") or []) if isinstance(p, str) and p]
        if not branch_pats or not path_pats:
            errors.append(f"红线配置格式错误：红线规则 `{pid}` 缺少非空 branches 或 paths")
            continue
        reason = str(entry.get("reason") or "受保护路径须人工审批修改")
        parsed.append((pid, branch_pats, path_pats, reason))
    return parsed, errors


def check_protected_paths(
    root: Path,
    config: dict[str, Any],
    *,
    effective_ref: str | None = None,
    branch: str | None = None,
    include_schema_errors: bool = True,
    strict_git: bool = True,
    only_files: set[str] | None = None,
) -> list[str]:
    """Block changes to red-line paths when running on matching restricted branches."""
    parsed, schema_errors = _parse_protected_paths(config)
    violations: list[str] = list(schema_errors) if include_schema_errors else []
    if not parsed:
        return violations

    cur_branch = _current_branch(root, branch)
    if not cur_branch:
        return violations

    matching_rules = [(pid, path_pats, reason) for pid, branch_pats, path_pats, reason in parsed
                      if _matches_any(cur_branch, branch_pats)]
    if not matching_rules:
        return violations

    changed, git_errors = _changed_files_for_branch(root, effective_ref, strict_git=strict_git)
    violations.extend(git_errors)
    if only_files is not None:
        changed = [rel for rel in changed if rel in only_files]
    for pid, path_pats, reason in matching_rules:
        hit_paths = [rel for rel in changed if _matches_any(rel, path_pats)]
        if hit_paths:
            preview = ", ".join(hit_paths[:5]) + (f" 等 {len(hit_paths)} 个文件" if len(hit_paths) > 5 else "")
            violations.append(
                f"分支红线拦截 [{pid}]（分支 `{cur_branch}`）：禁止修改受保护路径 `{preview}`（{reason}）"
            )
    return violations


def evaluate_config(
    root: Path,
    config_path: Path | None,
    *,
    base_ref: str | None = None,
    block_escape_hatches: bool = False,
    branch: str | None = None,
    expected_config_rel: str | None = None,
    strict_git: bool = True,
    only_files: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return (violations, shrinkable_tips) for ratchet rules, protected_paths, and anti-tamper checks."""
    config: dict[str, Any] = {"version": 1, "rules": []}
    if config_path is not None:
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return [f"无法读取棘轮配置 {config_path}: {exc}"], []
        if not isinstance(loaded, dict) or not isinstance(loaded.get("rules"), list):
            return [f"棘轮配置格式错误（需要顶层 rules 数组）: {config_path}"], []
        config = loaded

    violations: list[str] = []
    tips: list[str] = []

    effective_ref, base_err = _resolve_effective_base(root, base_ref)
    if base_err:
        return [base_err], []

    config_rel: str | None = expected_config_rel
    if config_path is not None:
        try:
            config_rel = config_path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            config_rel = expected_config_rel

    _, prot_schema_errors = _parse_protected_paths(config)
    violations.extend(prot_schema_errors)

    old_cfg: dict[str, Any] | None = None
    old_cfg_existed = False
    if effective_ref and config_rel:
        old_raw, show_err = _git_show_text_checked(root, effective_ref, config_rel, strict=strict_git)
        if show_err:
            violations.append(show_err)
        elif old_raw is not None:
            old_cfg_existed = True
            try:
                parsed_old = json.loads(old_raw)
                if isinstance(parsed_old, dict):
                    old_cfg = parsed_old
            except json.JSONDecodeError:
                old_cfg = None

    # Branch red-lines are NEVER bypassed by ALLOW_GUARD_CHANGE=1.
    prot_violations = check_protected_paths(
        root,
        config,
        effective_ref=effective_ref,
        branch=branch,
        include_schema_errors=False,
        strict_git=strict_git,
        only_files=only_files,
    )
    if config_path is None and old_cfg is not None:
        prot_violations.extend(
            check_protected_paths(
                root,
                old_cfg,
                effective_ref=effective_ref,
                branch=branch,
                strict_git=strict_git,
                only_files=only_files,
            )
        )
    violations.extend(prot_violations)

    if os.environ.get("ALLOW_GUARD_CHANGE") != "1":
        if old_cfg_existed:
            if config_path is None:
                violations.append(f"基线防篡改：受保护配置文件 `{config_rel}` 被私自删除")
            elif old_cfg is not None:
                violations.extend(check_baseline_tamper(old_cfg, config))
        if effective_ref:
            violations.extend(check_invariants_tamper(root, effective_ref, strict_git=strict_git, only_files=only_files))
        if effective_ref and (block_escape_hatches or bool(config.get("block_escape_hatches", False))):
            violations.extend(check_escape_hatches_diff(root, effective_ref, strict_git=strict_git, only_files=only_files))

    rules = config.get("rules") or []
    if not rules:
        return violations, tips

    files, truncated = _iter_repo_files(root, only_files=only_files)
    if truncated:
        violations.append(f"扫描不完整：仓库文件数超过上限 {MAX_FILES_PER_SCAN}，棘轮检查结果不可信")
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("id") or "<unnamed>")
        kind = _rule_kind(rule)
        max_lines = _rule_max_lines(rule) if kind == "code_lines" else 0
        hits, rule_errors, skipped_rels = _evaluate_rule(root, files, rule)
        violations.extend(rule_errors)
        if rule_errors:
            continue
        baseline_raw = rule.get("baseline")
        baseline: dict[str, int] = {}
        if isinstance(baseline_raw, dict):
            for k, v in baseline_raw.items():
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    baseline[str(k).replace("\\", "/")] = v

        for srel in sorted(skipped_rels):
            if srel in baseline or kind == "code_lines":
                violations.append(f"[{rule_id}] 扫描不完整：无法完整读取 `{srel}`（超过大小上限或读取失败）")

        if only_files is not None:
            all_paths = sorted(set(hits.keys()) | (set(baseline.keys()) & only_files))
        else:
            all_paths = sorted(set(hits.keys()) | set(baseline.keys()))
        for rel in all_paths:
            if rel in skipped_rels:
                continue
            lines = hits.get(rel, [])
            cur = len(lines)
            default_cap = max_lines if (kind == "code_lines" and max_lines is not None) else 0
            if kind == "code_lines":
                allowed = max(default_cap, baseline[rel]) if rel in baseline else default_cap
            else:
                allowed = baseline.get(rel, 0)
            if cur > allowed:
                if kind == "code_lines":
                    violations.append(
                        f"[{rule_id}] {rel}: 有效代码 {cur} 行 > 上限 {allowed} 行"
                    )
                else:
                    sample = ",".join(str(x) for x in lines[:5])
                    more = f" 等 {len(lines)} 处" if len(lines) > 5 else ""
                    violations.append(
                        f"[{rule_id}] {rel}: 当前 {cur} 处 > 基线 {allowed} 处（行号: {sample}{more}）"
                    )
            elif rel in baseline and (cur < baseline[rel] or (kind == "code_lines" and baseline[rel] <= default_cap)):
                tips.append(f"[{rule_id}] {rel}: {baseline[rel]} -> {cur}")

    return violations, tips


def shrink_config(root: Path, config_path: Path, *, write: bool = False) -> tuple[list[str], dict[str, Any]]:
    """Compute a strictly non-increasing baseline tightening; never raises counts or drops unreadable files."""
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("rules"), list):
        raise ValueError(f"棘轮配置格式错误: {config_path}")

    files, truncated = _iter_repo_files(root)
    if truncated:
        raise RuntimeError(f"仓库文件数超过扫描上限 {MAX_FILES_PER_SCAN}，拒绝执行 shrink 以免误删基线")
    changes: list[str] = []
    updated = json.loads(json.dumps(config))

    for rule in updated["rules"]:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("id") or "<unnamed>")
        kind = _rule_kind(rule)
        drop_at = (_rule_max_lines(rule) or 0) if kind == "code_lines" else 0
        hits, rule_errors, skipped_rels = _evaluate_rule(root, files, rule)
        if rule_errors:
            continue
        baseline = rule.get("baseline")
        if not isinstance(baseline, dict):
            continue
        new_baseline: dict[str, int] = {}
        for rel in sorted(baseline.keys()):
            old_val = baseline[rel]
            if not isinstance(old_val, int) or isinstance(old_val, bool):
                new_baseline[rel] = old_val
                continue
            rel_norm = rel.replace("\\", "/")
            if rel_norm in skipped_rels:
                # Preserve baseline untouched when the file was skipped (oversized/unreadable).
                new_baseline[rel] = old_val
                continue
            cur = len(hits.get(rel_norm, []))
            tightened = min(old_val, cur)
            if tightened <= drop_at:
                if kind == "code_lines" and drop_at > 0:
                    changes.append(f"[{rule_id}] {rel}: {old_val} -> 移出基线（<= max_lines {drop_at}）")
                elif tightened < old_val:
                    changes.append(f"[{rule_id}] {rel}: {old_val} -> {tightened}")
                else:
                    changes.append(f"[{rule_id}] {rel}: {old_val} -> 移出基线")
            else:
                if tightened < old_val:
                    changes.append(f"[{rule_id}] {rel}: {old_val} -> {tightened}")
                new_baseline[rel] = tightened
        rule["baseline"] = new_baseline

    if write and changes:
        config_path.write_text(json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return changes, updated


def init_scaffold(target: Path) -> list[str]:
    """Create starter `.guard/ratchet.json` and `tests/invariants/README.md` if missing."""
    created: list[str] = []
    cfg = target / DEFAULT_CONFIG_REL
    if not cfg.exists():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(STARTER_CONFIG, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        created.append(DEFAULT_CONFIG_REL)
    inv_readme = target / "tests" / "invariants" / "README.md"
    if not inv_readme.exists():
        inv_readme.parent.mkdir(parents=True, exist_ok=True)
        inv_readme.write_text(INVARIANTS_README, encoding="utf-8")
        created.append("tests/invariants/README.md")
    return created


def reminder(cwd: Path, root: Path, payload: dict[str, Any] | None = None) -> str | None:
    """Optional Stop-hook reminder for stop_guard.py; gates on current-turn edits when payload is provided."""
    try:
        targets: list[tuple[Path, set[str] | None]] = []
        if payload is not None:
            from stop_evidence import edit_paths, locate, turn_edits, worktree_roots

            deadline = time.monotonic() + 2.0
            edits = turn_edits(payload, deadline)
            if not edits:
                return None
            roots = worktree_roots(cwd, deadline)
            if not roots:
                roots = [Path(root).resolve()]
            by_wt: dict[Path, set[str]] = {}
            for _, tool, data in edits:
                for value, _, _ in edit_paths(tool, data):
                    located = locate(value, roots)
                    if located is not None:
                        _, wt, rel = located
                        by_wt.setdefault(wt, set()).add(rel)
            if not by_wt:
                return None
            for wt, rels in sorted(by_wt.items()):
                # Full scan only when the ratchet config itself was touched; otherwise check only files edited this turn.
                scope = None if DEFAULT_CONFIG_REL in rels else rels
                targets.append((wt, scope))
        else:
            targets.append((Path(root).resolve(), None))

        violations: list[str] = []
        for wt, only_files in targets:
            cfg = wt / DEFAULT_CONFIG_REL
            cfg_arg: Path | None = cfg if cfg.is_file() else None
            if cfg_arg is None and (only_files is None or DEFAULT_CONFIG_REL not in only_files):
                continue
            wt_violations, _ = evaluate_config(
                wt,
                cfg_arg,
                expected_config_rel=DEFAULT_CONFIG_REL,
                strict_git=False,
                only_files=only_files,
            )
            violations.extend(wt_violations)
        if not violations:
            return None
        preview = "; ".join(violations[:3])
        extra = f" 等共 {len(violations)} 处" if len(violations) > 3 else ""
        return (
            f"[harness] 棘轮门禁未通过（{preview}{extra}）："
            "请移除新增违规并保持基线只减不增；跑 `python3 .claude/hooks/ratchet_guard.py check` 查看详情。"
        )
    except Exception:
        return None


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.dir).resolve()
    if not target.is_dir():
        print(f"目标目录不存在: {target}", file=sys.stderr)
        return 1
    created = init_scaffold(target)
    if created:
        for rel in created:
            print(f"  + {rel}")
    else:
        print("已存在 .guard/ratchet.json 与 tests/invariants/README.md，保持原样。")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    cfg = Path(args.config)
    if not cfg.is_absolute():
        cfg = root / cfg
    try:
        expected_rel = cfg.resolve().relative_to(root).as_posix()
    except ValueError:
        expected_rel = None
    cfg_arg: Path | None = cfg if cfg.is_file() else None
    if cfg_arg is None and not args.allow_missing_config:
        print(f"未找到棘轮配置 {cfg}（可先运行 ratchet_guard.py init）", file=sys.stderr)
        return 1
    violations, tips = evaluate_config(
        root,
        cfg_arg,
        base_ref=args.base,
        block_escape_hatches=args.block_escape_hatches,
        expected_config_rel=expected_rel,
    )
    if tips:
        print("[ratchet] 以下基线可收紧（运行 ratchet_guard.py shrink --write）：")
        for t in tips[:10]:
            print(f"  - {t}")
    if violations:
        print("[ratchet] 棘轮门禁失败：", file=sys.stderr)
        for v in violations[:20]:
            print(f"  ! {v}", file=sys.stderr)
        if len(violations) > 20:
            print(f"  ... 另有 {len(violations) - 20} 处违规", file=sys.stderr)
        return 1
    print("ratchet_guard: OK")
    return 0


def _cmd_shrink(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    cfg = Path(args.config)
    if not cfg.is_absolute():
        cfg = root / cfg
    if not cfg.is_file():
        print(f"未找到棘轮配置 {cfg}", file=sys.stderr)
        return 1
    try:
        changes, _ = shrink_config(root, cfg, write=args.write)
    except (ValueError, RuntimeError) as exc:
        print(f"[ratchet] {exc}", file=sys.stderr)
        return 1
    if not changes:
        print("基线已是当前最紧值，无需缩减。")
        return 0
    verb = "已收紧" if args.write else "可收紧（加 --write 落盘）"
    print(f"[ratchet] {verb} {len(changes)} 项：")
    for ch in changes:
        print(f"  - {ch}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project-level monotonic ratchet guard.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Create starter .guard/ratchet.json and tests/invariants/README.md")
    p_init.add_argument("dir", nargs="?", default=".")
    p_init.set_defaults(func=_cmd_init)

    p_check = sub.add_parser("check", help="Check all ratchet rules and baseline monotonicity")
    p_check.add_argument("--root", default=".")
    p_check.add_argument("--config", default=DEFAULT_CONFIG_REL)
    p_check.add_argument("--base", default=None, help="Git ref for baseline anti-tamper comparison (default: HEAD)")
    p_check.add_argument(
        "--block-escape-hatches",
        action="store_true",
        help="Also block newly added lint/type escape hatches vs --base unless marked with guard-allow:",
    )
    p_check.add_argument(
        "--allow-missing-config",
        action="store_true",
        help="Still run invariant/baseline anti-tamper checks even when .guard/ratchet.json is absent",
    )
    p_check.set_defaults(func=_cmd_check)

    p_shrink = sub.add_parser("shrink", help="Tighten baselines downward to current counts (never increases)")
    p_shrink.add_argument("--root", default=".")
    p_shrink.add_argument("--config", default=DEFAULT_CONFIG_REL)
    p_shrink.add_argument("--write", action="store_true", help="Write tightened baseline back to config file")
    p_shrink.set_defaults(func=_cmd_shrink)

    ns = parser.parse_args(argv)
    return ns.func(ns)


if __name__ == "__main__":
    raise SystemExit(main())
