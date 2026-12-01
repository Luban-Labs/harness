#!/usr/bin/env python3
"""Find documents whose cited files changed, for Stop intake and lint preflight."""

from collections import Counter, defaultdict
from itertools import combinations
import os
from pathlib import Path, PurePosixPath
import re
import sys
import time

sys.dont_write_bytecode = True

from judgment_twins import code_file
from judgments import (checked_commit, inspect_project_file, parse_section_fields, read_no_follow,
                       resolve_project_path, resolve_root, table_issues)
from session_start import CORE_TABLE, archived_tasks, core_judgment_entries, markdown_fences
from stop_evidence import git, git_root, shown


TIME_BUDGET = 1.5
LINT_BUDGET = 30
LIST_LIMIT = 3
ARCHIVE_THRESHOLD = 5
ARCHIVE = PurePosixPath(".scratch/archive")
LINT_SUBJECT = "docs(lint):"
DOCUMENT_CHECK = re.compile(r"\s*<!--\s*核对\s*[:：]\s*(.*?)\s*-->\s*")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)(?:\s+#+)?\s*$")
PATH_NAME = re.compile(r"[\w./-]+")
FILE_SUFFIX = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}")


def check_time(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("document checks ran out of time")


def git_text(root, deadline, *args):
    value = git(root, deadline, *args)
    if value is None:
        raise RuntimeError(f"git {args[0]} failed")
    return value


def path_history(root, deadline, revision, paths, *, first_parent=True):
    """Read commit/path batches newest first, including changes that were later reverted."""
    if not paths or not revision:
        return []
    traversal = "--first-parent" if first_parent else "--full-history"
    output = git_text(root, deadline, "--literal-pathspecs", "log", traversal,
                      "--relative", "--diff-merges=first-parent", "--no-renames",
                      "--format=%x00%H", "--name-only", "-z", revision, "--", *sorted(paths))
    batches = []
    fields = iter(output.split("\0"))
    for field in fields:
        check_time(deadline)
        if not field:
            if commit := next(fields, None):
                batches.append((commit, set()))
        else:
            # Git adds one line break before its first filename in each batch.
            changed = batches[-1][1]
            changed.add(field if changed else field.removeprefix("\n"))
    return batches


def implicit_checks(root, deadline, history, names):
    """Find the last commit changing each named card, including text removed from it."""
    if not history or not names:
        return {}
    prefix = git_text(root, deadline, "rev-parse", "--show-prefix").removesuffix("\n")

    def cards_at(commit):
        text = git(root, deadline, "show", f"{commit}:{prefix}{CORE_TABLE}") if commit else None
        return {name: section for name, _, section in core_judgment_entries(root, deadline, text=text or "")}

    checked, commit = {}, history[0]
    current = cards_at(commit)
    pending = names & current.keys()
    for older in [*history[1:], None]:
        if not pending:
            break
        previous = cards_at(older)
        for name in tuple(pending):
            check_time(deadline)
            if current[name] != previous.get(name):
                checked[name] = commit
                pending.remove(name)
        current, commit = previous, older
    return checked


def is_ancestor(root, deadline, earlier, later):
    return earlier == later or git(root, deadline, "merge-base", "--is-ancestor", earlier, later) is not None


def valid_check_commits(root, deadline, head, stamps):
    """Resolve check hashes that name a commit on HEAD's history."""
    if not head:
        return {}
    explicit = {}
    for stamp in sorted({value for value in stamps if value}):
        base = (git(root, deadline, "rev-parse", "--verify", f"{stamp}^{{commit}}") or "").strip()
        if base and is_ancestor(root, deadline, base, head):
            explicit[stamp] = base
    return explicit


def card_references(root, deadline, head, entries, table_history):
    """Pair cited files with a check commit and flag any unusable explicit check."""
    cards = []
    for name, implementations, section in entries:
        fields = parse_section_fields(section)[0]
        if implementations or "核对" in fields:
            cards.append((name, {path for path, _ in implementations},
                          checked_commit(fields.get("核对", "")), "核对" in fields))
    explicit = valid_check_commits(root, deadline, head, (stamp for _, _, stamp, _ in cards))
    implicit = implicit_checks(root, deadline, table_history,
                               {name for name, paths, stamp, _ in cards if paths and stamp not in explicit})
    return [(name, paths, explicit.get(stamp, implicit.get(name)), declared and stamp not in explicit)
            for name, paths, stamp, declared in cards]


def changed_since(root, deadline, head, references):
    """Find cited paths changed in commits reachable from HEAD after each baseline."""
    watched = defaultdict(set)
    for base, paths in references:
        check_time(deadline)
        if base and base != head:
            watched[base].update(paths)
    return {base: {path for _, changed in path_history(
        root, deadline, f"{base}..{head}", paths, first_parent=False) for path in changed}
        for base, paths in watched.items()}


def tracked_files(root, deadline):
    return {name for name in git_text(root, deadline, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0") if name}


def document_references(root, text, deadline, tracked):
    """Read unique section/path references and the standalone check comment.

    A bare or partial path (`judgments.py`, `hooks/judgments.py`) resolves to every tracked file it ends.
    """
    title, seen, references, stamp = "", set(), [], None
    for line, fenced in markdown_fences(text.splitlines()):
        check_time(deadline)
        if fenced:
            continue
        if check := DOCUMENT_CHECK.fullmatch(line):
            stamp = check[1]
            continue
        if heading := HEADING.fullmatch(line):
            title = heading[1]
        for match in CODE_SPAN.finditer(line):
            token = match[2].strip().partition(":")[0].removeprefix("./")
            parts = token.split("/")
            if (not token or len(token) > 4096 or not token.isprintable()
                    or any(part in {"", ".", ".."} for part in parts)):
                continue
            _, path = resolve_project_path(root, root / token)
            if path is None:
                continue
            try:
                if path.is_dir():
                    continue
                is_file = path.is_file()
                file_suffix = FILE_SUFFIX.fullmatch(Path(token).suffix)
                plausible = PATH_NAME.fullmatch(token) and (
                    file_suffix or (len(parts) > 1 and (root / parts[0]).is_dir())
                )
            except OSError:
                continue
            if not is_file and ("/" in token or file_suffix):
                suffix = "/" + token
                found = sorted(name for name in tracked if name.endswith(suffix)
                               and inspect_project_file(root, name)[0] == "ok")
                if found:
                    for name in found:
                        if (title, name) not in seen:
                            seen.add((title, name))
                            references.append((title, name))
                    continue
            if (title, token) in seen or not (is_file or plausible):
                continue
            seen.add((title, token))
            references.append((title, token))
    return references, stamp


def document_baselines(root, deadline, head, latest, documents):
    stamps = {doc: checked_commit(stamp) for doc, (_, stamp) in documents.items() if stamp is not None}
    explicit = valid_check_commits(root, deadline, head, stamps.values())
    invalid = [doc for doc, stamp in stamps.items() if stamp not in explicit]
    baselines = {}
    for doc in documents:
        check_time(deadline)
        edited = latest.get(doc)
        checked = explicit.get(stamps.get(doc))
        # A check from a different branch does not cover a later edit to this document.
        if checked and (not edited or checked == head or is_ancestor(root, deadline, edited, checked)):
            baselines[doc] = checked
        else:
            baselines[doc] = edited
    return baselines, invalid


def document_files(root, deadline):
    yield "AGENTS.md"
    docs = root / "docs"
    try:
        if docs.is_symlink():
            return
    except OSError:
        return
    for folder, dirs, files in os.walk(docs, followlinks=False):
        check_time(deadline)
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".md"):
                yield (Path(folder) / name).relative_to(root).as_posix()


def missing_file(root, path):
    _, resolved = resolve_project_path(root, root / path)
    try:
        return resolved is None or not resolved.is_file()
    except OSError:
        return True


def document_checks(root, deadline):
    """Collect the same pending cards and document drift for intake and lint."""
    entries, documents, missing, sizes, unreadable = [], {}, [], {}, []
    tracked = tracked_files(root, deadline) if git_root(root, deadline) is not None else set()
    for relative in document_files(root, deadline):
        check_time(deadline)
        status, doc = inspect_project_file(root, relative)
        if status == "error":
            unreadable.append(relative)
        if doc is None:
            continue
        try:
            sizes[relative] = doc.stat().st_size
            if relative == CORE_TABLE:
                entries = core_judgment_entries(root, deadline, text=read_no_follow(doc))
            elif not relative.startswith("docs/adr/"):
                documents[relative] = document_references(root, read_no_follow(doc), deadline, tracked)
        except TimeoutError:
            raise
        except (OSError, RuntimeError, ValueError):
            unreadable.append(relative)
    head = (git(root, deadline, "rev-parse", "--verify", "HEAD") or "").strip()
    history = path_history(root, deadline, head, {CORE_TABLE, *documents})
    latest = {}
    for commit, paths in history:
        for path in paths:
            latest.setdefault(path, commit)
    table_history = [commit for commit, paths in history if CORE_TABLE in paths]
    card_refs = card_references(root, deadline, head, entries, table_history)
    doc_bases, invalid_docs = document_baselines(root, deadline, head, latest, documents)
    changed = changed_since(root, deadline, head, [
        *((base, paths) for _, paths, base, _ in card_refs),
        *((doc_bases[doc], {path for _, path in refs}) for doc, (refs, _) in documents.items() if refs),
    ])
    drift = []
    for doc, (references, _) in documents.items():
        for title, path in references:
            check_time(deadline)
            if missing_file(root, path):
                missing.append((doc, title, path))
            # Only code drifts a document; a document named by another has its own checks.
            if not path.endswith(".md") and path in changed.get(doc_bases[doc], ()):
                drift.append((doc, title, path))
    cards = []
    for name, paths, base, invalid in card_refs:
        touched = paths.intersection(changed.get(base, ()))
        if invalid or touched:
            cards.append((name, sorted(touched), invalid))
    return cards, drift, invalid_docs, missing, sizes, entries, unreadable


def recent_archives(root, deadline):
    names = {task["name"] for task in archived_tasks(root, deadline=deadline)}
    if len(names) < ARCHIVE_THRESHOLD:
        return len(names)
    if not git(root, deadline, "rev-parse", "--verify", "HEAD"):
        return len(names)
    for row in git_text(root, deadline, "log", "--format=%H%x00%s", "HEAD").splitlines():
        check_time(deadline)
        commit, _, subject = row.partition("\0")
        if not subject.startswith(LINT_SUBJECT):
            continue
        for item in git_text(root, deadline, "ls-tree", "-rz", commit, "--", str(ARCHIVE)).split("\0"):
            check_time(deadline)
            meta, _, name = item.partition("\t")
            path = PurePosixPath(name)
            if meta.startswith("100") and path.name == "spec.md" and path.parent.parent == ARCHIVE:
                names.discard(path.parent.name)
        break
    return len(names)


def similar_modules(root, deadline):
    """Compare same-name source modules in separate directory branches by nonblank line overlap."""
    if git_root(root, deadline) is None:
        return []
    groups = defaultdict(list)
    for name in sorted(set(git_text(root, deadline, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0"))):
        check_time(deadline)
        if code_file(name):
            _, path = inspect_project_file(root, name)
            if path is not None:
                groups[path.name].append(path)
    matches = []
    for paths in groups.values():
        check_time(deadline)
        if len(paths) < 2:
            continue
        lines = {}
        for path in paths:
            check_time(deadline)
            try:
                lines[path] = Counter(line.strip() for line in read_no_follow(path).splitlines() if line.strip())
            except (OSError, UnicodeError):
                continue
        for left, right in combinations(lines, 2):
            check_time(deadline)
            if left.parent.is_relative_to(right.parent) or right.parent.is_relative_to(left.parent):
                continue
            total = sum(lines[left].values()) + sum(lines[right].values())
            if total and 5 * sum((lines[left] & lines[right]).values()) >= 2 * total:
                matches.append(f"{left.relative_to(root)} ↔ {right.relative_to(root)}")
    return matches


def card_line(card):
    name, paths, invalid = card
    label = f"{name}（核对无效）" if invalid else name
    return f"{label} ← {', '.join(paths)}" if paths else label


def citation_line(reference):
    doc, title, path = reference
    return f"{doc}{f'「{title}」' if title else ''} → {path}"


def reminder(cwd, root, task_root):
    deadline = time.monotonic() + TIME_BUDGET
    # A linked code worktree can use Tasks stored in the main worktree.
    worktree = git_root(cwd, deadline)
    if worktree is not None and not root.is_relative_to(worktree):
        root = worktree
    cards, drift, invalid_docs, *_ = document_checks(root, deadline)
    archived = recent_archives(task_root, deadline)
    lines = []
    if cards:
        lines.append(f"[harness] 待核卡(共 {len(cards)} 张):"
                     + ";".join(shown(card_line(card)) for card in cards[:LIST_LIMIT]))
    if drift:
        lines.append(f"[harness] 点名了改过文件的文档(共 {len(drift)} 条):"
                     + ";".join(shown(citation_line(ref)) for ref in drift[:LIST_LIMIT]))
    if invalid_docs:
        lines.append(f"[harness] 文档核对无效(共 {len(invalid_docs)} 份):"
                     + ";".join(shown(doc) for doc in invalid_docs[:LIST_LIMIT]))
    if archived >= ARCHIVE_THRESHOLD:
        lines.append(f"[harness] 该跑文档 lint:上次 lint 以来新归档 {archived} 个 Task;归档后派一个代理照 "
                     "docs/rules/harness.md「文档 lint」跑一轮,先跑 python3 .claude/hooks/doc_sync.py lint。")
    check_time(deadline)
    return "\n".join(lines)


def lint(root):
    deadline = time.monotonic() + LINT_BUDGET
    cards, drift, invalid_docs, missing, sizes, entries, unreadable = document_checks(root, deadline)
    shape, orphans = table_issues(root, entries=entries, deadline=deadline)
    absent = [(CORE_TABLE, name, path) for name, refs, _ in entries for path in dict(refs)
              if missing_file(root, path)]
    groups = (
        ("待核卡", map(card_line, cards)),
        ("文档漂移", map(citation_line, drift)),
        ("文档核对无效", invalid_docs),
        ("找不到的路径", map(citation_line, [*absent, *missing])),
        ("读不了的文档", unreadable),
        ("判断表形状", (f"{name}: {' / '.join(issues)}" for name, issues in shape)),
        ("孤儿详情", (f"{path}: {reason}" for path, reason in orphans)),
        ("兄弟目录同名相似模块", similar_modules(root, deadline)),
        ("文档字节", (f"{size} 字节  {path}" for path, size in sizes.items())),
    )
    output = []
    for heading, items in groups:
        check_time(deadline)
        lines = [shown(item) for item in items]
        output.extend([f"{heading}（{len(lines)}）", *(f"  {line}" for line in lines)])
    check_time(deadline)
    print("\n".join(output))


def main(argv):
    if argv != ["lint"]:
        if argv:
            print("用法: python3 .claude/hooks/doc_sync.py lint", file=sys.stderr)
        return 1 if argv else 0
    try:
        lint(resolve_root(Path.cwd()))
    except Exception as error:
        print(f"文档 lint 预检失败: {shown(str(error))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
