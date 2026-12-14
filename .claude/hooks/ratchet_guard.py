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
    pat = pattern.replace("\\", "/").lstrip("./")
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


def _scan_lines(path: Path, text: str, ignore_comments: bool) -> list[str]:
    if not ignore_comments:
        return text.splitlines()
    ext = path.suffix.lower()
    if ext == ".py":
        return _strip_python_comments(text)
    lines = text.splitlines()
    if ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".c", ".cpp", ".h"}:
        return ["" if line.lstrip().startswith("//") else line for line in lines]
    if ext in {".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml"}:
        return ["" if line.lstrip().startswith("#") else line for line in lines]
    return lines


def _iter_repo_files(root: Path) -> list[tuple[str, Path]]:
    results: list[tuple[str, Path]] = []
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
                return results
            fp = dp / fname
            if fp.is_symlink():
                continue
            rel = fp.relative_to(root).as_posix()
            results.append((rel, fp))
    return results


def _evaluate_rule(
    root: Path,
    files: list[tuple[str, Path]],
    rule: dict[str, Any],
) -> tuple[dict[str, list[int]], list[str]]:
    rule_id = str(rule.get("id") or "<unnamed>")
    raw_pattern = rule.get("pattern")
    if not isinstance(raw_pattern, str) or not raw_pattern:
        return {}, [f"[{rule_id}] 缺少合法的 pattern"]
    flags = 0 if rule.get("case_sensitive", True) else re.IGNORECASE
    try:
        regex = re.compile(raw_pattern, flags)
    except re.error as exc:
        return {}, [f"[{rule_id}] 正则无效: {exc}"]

    includes = [_glob_to_regex(p) for p in (rule.get("include") or ["**/*"]) if isinstance(p, str)]
    excludes = [_glob_to_regex(p) for p in (rule.get("exclude") or []) if isinstance(p, str)]
    ignore_comments = bool(rule.get("ignore_comments", True))

    hits: dict[str, list[int]] = {}
    for rel, fp in files:
        if includes and not _matches_any(rel, includes):
            continue
        if excludes and _matches_any(rel, excludes):
            continue
        try:
            if fp.stat().st_size > MAX_FILE_BYTES:
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = _scan_lines(fp, text, ignore_comments)
        matched_lines: list[int] = []
        for lineno, line in enumerate(lines, start=1):
            for _ in regex.finditer(line):
                matched_lines.append(lineno)
        if matched_lines:
            hits[rel] = matched_lines
    return hits, []


def check_baseline_tamper(
    old_config: dict[str, Any],
    new_config: dict[str, Any],
) -> list[str]:
    """Return violations if any rule was deleted or any file baseline increased."""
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
        old_base = old_rule.get("baseline") if isinstance(old_rule.get("baseline"), dict) else {}
        new_base = new_rule.get("baseline") if isinstance(new_rule.get("baseline"), dict) else {}
        for rel, raw_new in sorted(new_base.items()):
            if not isinstance(raw_new, int) or isinstance(raw_new, bool):
                continue
            raw_old = old_base.get(rel, 0)
            old_val = raw_old if isinstance(raw_old, int) and not isinstance(raw_old, bool) else 0
            if raw_new > old_val:
                violations.append(
                    f"基线防篡改：规则 `{rule_id}` 文件 `{rel}` 允许上限被扩大 ({old_val} -> {raw_new})"
                )
    return violations


def _run_git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "--no-pager", *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_show_text(root: Path, ref: str, rel_posix: str) -> str | None:
    proc = _run_git(root, ["show", f"{ref}:{rel_posix}"])
    if proc is None or proc.returncode != 0:
        return None
    return proc.stdout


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


def _parse_added_lines_by_file(unified_diff: str) -> dict[str, list[str]]:
    by_file: dict[str, list[str]] = {}
    current = ""
    for line in unified_diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            by_file.setdefault(current, [])
        elif line.startswith("+++ "):
            current = ""
        elif current and line.startswith("+") and not line.startswith("+++"):
            by_file[current].append(line[1:])
    return by_file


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


def check_invariants_tamper(root: Path, ref: str) -> list[str]:
    """Block unauthorized deletion/weakening of tests/invariants/ and *baseline*.json vs git ref."""
    ref_ok = _run_git(root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if ref_ok is None or ref_ok.returncode != 0:
        return []

    violations: list[str] = []

    del_proc = _run_git(root, ["diff", "--name-only", "--no-renames", "--diff-filter=D", ref])
    if del_proc and del_proc.returncode == 0:
        for rel in del_proc.stdout.splitlines():
            rel = rel.strip()
            if not rel or _is_skipped_diff_path(rel):
                continue
            if _is_invariants_any_file(rel) or _is_baseline_json(rel):
                violations.append(f"不变量防篡改：禁止私自删除受保护文件 `{rel}`")

    diff_proc = _run_git(root, ["diff", "--unified=0", "--no-color", "--no-renames", "--diff-filter=AM", ref])
    if diff_proc and diff_proc.returncode == 0 and diff_proc.stdout.strip():
        added_by_file = _parse_added_lines_by_file(diff_proc.stdout)
        for rel, added_lines in sorted(added_by_file.items()):
            if _is_skipped_diff_path(rel):
                continue
            full = root / rel
            if _is_invariants_code_file(rel):
                old_text = _git_show_text(root, ref, rel)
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
                if Path(rel).suffix.lower() in PY_EXTS:
                    for raw in added_lines:
                        stripped = raw.strip()
                        if not stripped or stripped.startswith("#") or GUARD_ALLOW_MARKER in raw:
                            continue
                        if PY_INVARIANT_SKIP_RE.search(raw):
                            violations.append(
                                f"不变量防篡改：`{rel}` 禁止新增跳过标记（{stripped[:80]}）"
                            )
            elif _is_baseline_json(rel):
                old_text = _git_show_text(root, ref, rel)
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


def check_escape_hatches_diff(root: Path, ref: str) -> list[str]:
    """Block newly added lint/type escape hatches vs git ref unless annotated with `guard-allow:`."""
    ref_ok = _run_git(root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if ref_ok is None or ref_ok.returncode != 0:
        return []

    added_by_file: dict[str, list[str]] = {}
    diff_proc = _run_git(root, ["diff", "--unified=0", "--no-color", "--no-renames", "--diff-filter=ACMR", ref])
    if diff_proc and diff_proc.returncode == 0 and diff_proc.stdout.strip():
        added_by_file.update(_parse_added_lines_by_file(diff_proc.stdout))

    untracked = _run_git(root, ["ls-files", "--others", "--exclude-standard"])
    if untracked and untracked.returncode == 0:
        for rel in untracked.stdout.splitlines()[:100]:
            rel = rel.strip()
            if not rel or rel in added_by_file or _is_skipped_diff_path(rel):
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


def evaluate_config(
    root: Path,
    config_path: Path | None,
    *,
    base_ref: str | None = None,
    block_escape_hatches: bool = False,
) -> tuple[list[str], list[str]]:
    """Return (violations, shrinkable_tips) for ratchet rules and anti-tamper checks."""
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
    ref = base_ref or "HEAD"

    if os.environ.get("ALLOW_GUARD_CHANGE") != "1":
        if config_path is not None:
            try:
                config_rel = config_path.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:
                config_rel = None
            if config_rel:
                old_cfg = _git_show_json(root, ref, config_rel)
                if old_cfg is not None:
                    violations.extend(check_baseline_tamper(old_cfg, config))
        violations.extend(check_invariants_tamper(root, ref))
        if block_escape_hatches or bool(config.get("block_escape_hatches", False)):
            violations.extend(check_escape_hatches_diff(root, ref))

    rules = config.get("rules") or []
    if not rules:
        return violations, tips

    files = _iter_repo_files(root)
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("id") or "<unnamed>")
        hits, rule_errors = _evaluate_rule(root, files, rule)
        violations.extend(rule_errors)
        if rule_errors:
            continue
        baseline_raw = rule.get("baseline")
        baseline: dict[str, int] = {}
        if isinstance(baseline_raw, dict):
            for k, v in baseline_raw.items():
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    baseline[str(k).replace("\\", "/")] = v

        all_paths = sorted(set(hits.keys()) | set(baseline.keys()))
        for rel in all_paths:
            lines = hits.get(rel, [])
            cur = len(lines)
            allowed = baseline.get(rel, 0)
            if cur > allowed:
                sample = ",".join(str(x) for x in lines[:5])
                more = f" 等 {len(lines)} 处" if len(lines) > 5 else ""
                violations.append(
                    f"[{rule_id}] {rel}: 当前 {cur} 处 > 基线 {allowed} 处（行号: {sample}{more}）"
                )
            elif cur < allowed:
                tips.append(f"[{rule_id}] {rel}: {allowed} -> {cur}")

    return violations, tips


def shrink_config(root: Path, config_path: Path, *, write: bool = False) -> tuple[list[str], dict[str, Any]]:
    """Compute a strictly non-increasing baseline tightening; never raises counts."""
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("rules"), list):
        raise ValueError(f"棘轮配置格式错误: {config_path}")

    files = _iter_repo_files(root)
    changes: list[str] = []
    updated = json.loads(json.dumps(config))

    for rule in updated["rules"]:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("id") or "<unnamed>")
        hits, rule_errors = _evaluate_rule(root, files, rule)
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
            cur = len(hits.get(rel.replace("\\", "/"), []))
            tightened = min(old_val, cur)
            if tightened < old_val:
                changes.append(f"[{rule_id}] {rel}: {old_val} -> {tightened}")
            if tightened > 0:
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


def reminder(cwd: Path, root: Path) -> str | None:
    """Optional Stop-hook reminder for stop_guard.py; silent when `.guard/ratchet.json` is absent."""
    try:
        cfg = root / DEFAULT_CONFIG_REL
        if not cfg.is_file():
            return None
        violations, _ = evaluate_config(root, cfg)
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
    cfg_arg: Path | None = cfg if cfg.is_file() else None
    if cfg_arg is None and not args.allow_missing_config:
        print(f"未找到棘轮配置 {cfg}（可先运行 ratchet_guard.py init）", file=sys.stderr)
        return 1
    violations, tips = evaluate_config(
        root,
        cfg_arg,
        base_ref=args.base,
        block_escape_hatches=args.block_escape_hatches,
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
    changes, _ = shrink_config(root, cfg, write=args.write)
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
