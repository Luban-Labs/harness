#!/usr/bin/env python3
"""Find documents whose cited files changed, for Stop intake and lint preflight."""

from collections import Counter, defaultdict
from itertools import combinations
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time
from urllib.parse import unquote

sys.dont_write_bytecode = True

from judgment_twins import code_file
from judgments import (checked_commit, inspect_project_file, missing_file, parse_section_fields, read_no_follow,
                       resolve_project_path, resolve_root, table_issues)
from session_start import CORE_TABLE, archived_tasks, core_judgment_entries, markdown_fences
from stop_evidence import excluded_dir, git, git_root, shown


TIME_BUDGET = 1.5
LINT_BUDGET = 30
LIST_LIMIT = 3
ARCHIVE_THRESHOLD = 5
SIMILAR_MIN_SHARED = 8
LARGE_DOC_BYTES = 8192
REWORK_FALLBACK_COMMITS = 50
REWORK_FIX_THRESHOLD = 2
REWORK_SHA_LIMIT = 5
OBSERVATION_LIMIT = 15
_UNSET = object()
ARCHIVE = PurePosixPath(".scratch/archive")
LINT_SUBJECT = "docs(lint):"
OUTSIDE_DOC_EXCLUDED = frozenset({".scratch", ".agents", ".claude", "vendor", "node_modules"})
DOCUMENT_CHECK = re.compile(r"\s*<!--\s*核对\s*[:：]\s*(.*?)\s*-->\s*")
CARD_CHECK_LINE = re.compile(r"^-\s*核对\s*[:：]")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)(?:\s+#+)?\s*$")
PATH_NAME = re.compile(r"[\w./-]+")
GLOB_META = frozenset("*?[]\\")
FILE_SUFFIX = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}")
LINK_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
MD_LINK = re.compile(r"(?<![!\\])\[[^\]\r\n]*\]\(([^)\r\n]+)\)")
REVERT_SUBJECT = re.compile(r'^(?:revert(?:\([^)\r\n]*\))?!?:|revert\s+["“])', re.IGNORECASE)
FIX_SUBJECT = re.compile(r"^fix(?:\([^)\r\n]*\))?!?:", re.IGNORECASE)
OBSERVATION_LINE = re.compile(r"^\s*(?:[-*+]\s*)?观察\s*[:：]\s*(.+?)\s*$")


def check_time(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("document checks ran out of time")


def git_text(root, deadline, *args):
    value = git(root, deadline, *args)
    if value is None:
        raise RuntimeError(f"git {args[0]} failed")
    return value


def git_run(root, deadline, *args):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("repository check ran out of time")
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=remaining)


def git_head(root, deadline):
    """Return HEAD hash, '' only on a confirmed unborn branch, or raise on git failure."""
    if (resolved := git(root, deadline, "rev-parse", "--verify", "HEAD")) is not None:
        return resolved.strip()
    if (ref := (git(root, deadline, "symbolic-ref", "--quiet", "HEAD") or "").strip()):
        exists = git_run(root, deadline, "show-ref", "--verify", "--quiet", ref)
        if exists.returncode == 1 and not exists.stderr:
            return ""
    raise RuntimeError("git rev-parse HEAD failed")


def git_prefix(root, deadline, top=None):
    resolved = Path(root).resolve()
    if top is not None and resolved.is_relative_to(top):
        rel = resolved.relative_to(top).as_posix()
        return "" if rel == "." else f"{rel}/"
    return git_text(root, deadline, "rev-parse", "--show-prefix").removesuffix("\n")


def path_history(root, deadline, revision, paths):
    """Read first-parent commit/path batches newest first."""
    if not paths or not revision:
        return []
    output = git_text(root, deadline, "--literal-pathspecs", "log", "--first-parent",
                      "--relative", "--diff-merges=first-parent", "--no-renames",
                      "--format=%x00%H", "--name-only", "-z", revision, "--", *sorted(paths))
    batches, fields = [], iter(output.split("\0"))
    for field in fields:
        check_time(deadline)
        if not field:
            if commit := next(fields, None):
                batches.append((commit, set()))
        else:
            changed = batches[-1][1]
            changed.add(field if changed else field.removeprefix("\n"))
    return batches


def card_body(section):
    """Strip unfenced 核对: lines so stamp-only edits do not advance a card's baseline."""
    return "\n".join(line for line, fenced in markdown_fences(section.splitlines())
                     if fenced or not CARD_CHECK_LINE.match(line)).rstrip()


def implicit_checks(root, deadline, history, names, *, stop_at=None, prefix=None):
    """Find the last commit changing each named card's body (excluding 核对:), including removals."""
    if not history or not names:
        return {}
    prefix = git_prefix(root, deadline) if prefix is None else prefix

    def cards_at(commit):
        text = git(root, deadline, "show", f"{commit}:{prefix}{CORE_TABLE}") if commit else None
        return {n: card_body(s) for n, _, s in core_judgment_entries(root, deadline, text=text or "")}

    edited, commit = {}, history[0]
    current = cards_at(commit)
    pending = names & current.keys()
    for older in [*history[1:], None]:
        if stop_at:
            pending -= {name for name in pending if stop_at.get(name) == commit}
        if not pending:
            break
        previous = cards_at(older)
        for name in tuple(pending):
            check_time(deadline)
            if current[name] != previous.get(name):
                edited[name] = commit
                pending.remove(name)
        current, commit = previous, older
    return edited


def is_ancestor(root, deadline, earlier, later, cache=None):
    check_time(deadline)
    if earlier == later:
        return True
    key = (earlier, later)
    if cache is not None and key in cache:
        return cache[key]
    res = git_run(root, deadline, "merge-base", "--is-ancestor", earlier, later)
    if res.returncode not in (0, 1):
        raise RuntimeError("git merge-base failed")
    result = res.returncode == 0
    if cache is not None:
        cache[key] = result
    return result


def valid_check_commits(root, deadline, head, stamps, *, verified=None, ancestors=None):
    """Resolve check hashes via git rev-parse and verify ancestry on HEAD."""
    if not head:
        return {}
    explicit = {}
    for stamp in sorted({value for value in stamps if value}):
        check_time(deadline)
        if verified is not None and stamp in verified:
            base = verified[stamp]
        else:
            resolved = (git(root, deadline, "rev-parse", "--verify", f"{stamp}^{{commit}}") or "").strip()
            base = resolved if resolved and is_ancestor(root, deadline, resolved, head, ancestors) else None
            if verified is not None:
                verified[stamp] = base
        if base:
            explicit[stamp] = base
    return explicit


def newer_baseline(root, deadline, head, edited, checked, ancestors=None):
    """Use an explicit check commit only when it covers the latest recorded edit."""
    if checked and (not edited or checked == head or (edited != head and is_ancestor(root, deadline, edited, checked, ancestors))):
        return checked
    return edited


def card_references(root, deadline, head, entries, table_history, *, verified=None, ancestors=None, prefix=None):
    """Pair cited files with a check commit and flag any unusable explicit check."""
    cards = [
        (name, {path for path, _ in impls}, checked_commit(fields.get("核对", "")), "核对" in fields)
        for name, impls, section in entries
        for fields in (parse_section_fields(section)[0],)
        if impls or "核对" in fields
    ]
    explicit = valid_check_commits(root, deadline, head, (s for _, _, s, _ in cards),
                                   verified=verified, ancestors=ancestors)
    need_implicit, stop_at, latest_table = set(), {}, (table_history[0] if table_history else None)
    for name, paths, stamp, _ in cards:
        if not paths:
            continue
        checked = explicit.get(stamp)
        if checked is None:
            need_implicit.add(name)
            stop_at[name] = None
        elif latest_table and checked != head and (latest_table == head or not is_ancestor(root, deadline, latest_table, checked, ancestors)):
            need_implicit.add(name)
            stop_at[name] = checked if name not in stop_at else (checked if stop_at[name] == checked else None)
    implicit = implicit_checks(root, deadline, table_history, need_implicit, stop_at=stop_at, prefix=prefix)
    return [(name, paths, newer_baseline(root, deadline, head, implicit.get(name), explicit.get(stamp), ancestors),
             declared and stamp not in explicit)
            for name, paths, stamp, declared in cards]


def diff_content_paths(root, deadline, base, head, specs, *, base_paths=None):
    """List paths between base and head whose content, presence, or file type differs."""
    output = git_text(root, deadline, "diff", "--relative", "--raw", "--no-abbrev",
                      "--no-renames", "-z", base, head, "--", *specs)
    paths, fields = set(), iter(output.split("\0"))
    for meta in fields:
        check_time(deadline)
        if not meta:
            continue
        path, parts = next(fields, ""), meta.removeprefix(":").split()
        if len(parts) < 5 or not path:
            continue
        src_mode, dst_mode, src_oid, dst_oid, status = parts[:5]
        if base_paths is not None and status != "A":
            base_paths.add(path)
        if src_oid != dst_oid or status != "M" or src_mode[:3] != dst_mode[:3]:
            paths.add(path)
    return paths


def changed_since(root, deadline, head, literal_refs, suffix_refs=()):
    """Find cited paths whose tree content differs between each baseline and HEAD."""
    literal, suffix = defaultdict(set), defaultdict(set)
    for bucket, refs in ((literal, literal_refs), (suffix, suffix_refs)):
        for base, paths in refs:
            check_time(deadline)
            if head and base and base != head and paths:
                bucket[base].update(paths)
    changed = {}
    for base in sorted(literal.keys() | suffix.keys()):
        check_time(deadline)
        specs = [f":(literal){p}" for p in sorted(literal[base] | suffix[base])]
        specs.extend(f":(glob)**/{p}" for p in sorted(suffix[base])
                     if PATH_NAME.fullmatch(p) and GLOB_META.isdisjoint(p))
        src_paths = set()
        diff_paths = diff_content_paths(root, deadline, base, head, specs, base_paths=src_paths)
        by_name, src_by_name = index_by_name(diff_paths), index_by_name(src_paths)
        matched_suffix = set()
        for ref in suffix[base]:
            if "/" in ref:
                tail = "/" + ref
                if ref in diff_paths or any(n.endswith(tail) for n in by_name.get(ref.rsplit("/", 1)[-1], ())):
                    matched_suffix.add(ref)
            elif len(src_by_name.get(ref, ())) == 1 and by_name.get(ref):
                matched_suffix.add(ref)
        changed[base] = (literal[base] & diff_paths, matched_suffix)
    return changed


def tracked_files(root, deadline):
    return {name for name in git_text(root, deadline, "ls-files", "-z").split("\0") if name}


def index_by_name(paths):
    by_name = defaultdict(list)
    for name in sorted(paths):
        by_name[name.rsplit("/", 1)[-1]].append(name)
    return by_name


def inspect_citation(root, token, parts, file_suffix, path_cache):
    """Resolve root / token once and return (ok, is_file, plausible)."""
    if token in path_cache:
        return path_cache[token]
    _, path = resolve_project_path(root, root / token)
    result = (False, False, False)
    if path is not None:
        try:
            if not path.is_dir():
                plausible = bool(PATH_NAME.fullmatch(token) and (
                    file_suffix or (len(parts) > 1 and (root / parts[0]).is_dir())
                ))
                result = (True, path.is_file(), plausible)
        except OSError:
            pass
    path_cache[token] = result
    return result


def resolve_citation(token, is_file, file_suffix, candidates, has_git, is_project_file):
    """Resolve bare names by tracked uniqueness and partial paths by tracked suffix; None falls back."""
    if "/" not in token:
        if not has_git:
            return None
        if len(candidates) > 1:
            return []
        if len(candidates) == 1:
            name = candidates[0]
            if name == token:
                return [(token, True)] if is_file else None
            return ([(name, True)] if is_project_file(name) else None) if file_suffix else []
        return [] if is_file else None
    if not is_file:
        suffix = "/" + token
        if found := [(n, True) for n in candidates if n.endswith(suffix) and is_project_file(n)]:
            return found
    return None


def document_references(root, text, deadline, tracked, *, by_name=None, path_cache=None, inspected=None, has_git=None):
    """Read unique section/path references and the standalone check comment."""
    by_name = index_by_name(tracked) if by_name is None else by_name
    path_cache = {} if path_cache is None else path_cache
    inspected = {} if inspected is None else inspected
    has_git = bool(tracked) if has_git is None else has_git

    def is_project_file(name):
        if name not in inspected:
            inspected[name] = inspect_project_file(root, name)[0] == "ok"
        return inspected[name]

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
            if not token or len(token) > 4096 or not token.isprintable() or any(p in {"", ".", ".."} for p in parts):
                continue
            file_suffix = FILE_SUFFIX.fullmatch(os.path.splitext(parts[-1])[1])
            candidates = by_name.get(parts[-1], ())
            if has_git and not candidates and not (PATH_NAME.fullmatch(token) and ("/" in token or file_suffix)):
                continue
            ok, is_file, plausible = inspect_citation(root, token, parts, file_suffix, path_cache)
            if not ok:
                continue
            resolved = resolve_citation(token, is_file, file_suffix, candidates, has_git, is_project_file)
            for name, exact in (resolved if resolved is not None else ([(token, is_file)] if (is_file or plausible) else ())):
                if (title, name) not in seen:
                    seen.add((title, name))
                    references.append((title, name, exact))
    return references, stamp


def document_baselines(root, deadline, head, latest, documents, *, verified=None, ancestors=None):
    stamps = {doc: checked_commit(stamp) for doc, (_, stamp) in documents.items() if stamp is not None}
    explicit = valid_check_commits(root, deadline, head, stamps.values(), verified=verified, ancestors=ancestors)
    invalid = [doc for doc, stamp in stamps.items() if stamp not in explicit]
    baselines = {doc: newer_baseline(root, deadline, head, latest.get(doc), explicit.get(stamps.get(doc)), ancestors)
                 for doc in documents}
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
        yield from ((Path(folder) / n).relative_to(root).as_posix() for n in sorted(files) if n.endswith(".md"))


def tree_files(root, deadline, commit):
    """Index tracked files and symlinks under root in one commit by full path and basename."""
    files, by_name = set(), defaultdict(list)
    for item in git_text(root, deadline, "ls-tree", "-rz", commit).split("\0"):
        check_time(deadline)
        meta, _, name = item.partition("\t")
        if meta.startswith(("100", "120")) and name:
            files.add(name)
            by_name[name.rsplit("/", 1)[-1]].append(name)
    return files, by_name


def missing_citations(root, deadline, documents, doc_bases):
    """Find cited paths absent now that existed in their document's baseline commit."""
    missing, trees = [], {}
    for doc, (references, _) in documents.items():
        if not (base := doc_bases[doc]):
            continue
        for title, path, _ in references:
            check_time(deadline)
            if not missing_file(root, path):
                continue
            if base not in trees:
                trees[base] = tree_files(root, deadline, base)
            files, by_name = trees[base]
            if "/" in path:
                existed = path in files or any(n.endswith("/" + path) for n in by_name.get(path.rsplit("/", 1)[-1], ()))
            else:
                existed = len(by_name.get(path, ())) == 1
            if existed:
                missing.append((doc, title, path))
    return missing


def load_documents(root, deadline, top):
    """Read sizes, core judgment entries, and parsed citations with per-document error isolation."""
    entries, documents, sizes, unreadable, raw_docs = [], {}, {}, [], []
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
                raw_docs.append((relative, read_no_follow(doc)))
        except TimeoutError:
            raise
        except (OSError, RuntimeError, ValueError):
            unreadable.append(relative)
    if raw_docs:
        tracked = tracked_files(root, deadline) if top is not None else set()
        by_name, path_cache, inspected = index_by_name(tracked), {}, {}
        for relative, text in raw_docs:
            try:
                documents[relative] = document_references(
                    root, text, deadline, tracked,
                    by_name=by_name, path_cache=path_cache, inspected=inspected, has_git=top is not None,
                )
            except TimeoutError:
                raise
            except (OSError, RuntimeError, ValueError):
                unreadable.append(relative)
    return entries, documents, sizes, unreadable


def document_checks(root, deadline, *, top=None):
    """Collect the same pending cards and document drift for intake and lint."""
    root = Path(root).resolve()
    top = git_root(root, deadline) if top is None else top
    entries, documents, sizes, unreadable = load_documents(root, deadline, top)
    if top is not None and (entries or documents):
        head = git_head(root, deadline)
        history = path_history(root, deadline, head, ({CORE_TABLE} if entries else set()) | documents.keys())
    else:
        head, history = None, []
    latest = {}
    for commit, paths in history:
        for path in paths:
            latest.setdefault(path, commit)
    table_history = [commit for commit, paths in history if CORE_TABLE in paths]
    verified, ancestors = {}, {}
    prefix = git_prefix(root, deadline, top) if top is not None else ""
    card_refs = card_references(root, deadline, head, entries, table_history,
                                verified=verified, ancestors=ancestors, prefix=prefix)
    doc_bases, invalid_docs = document_baselines(root, deadline, head, latest, documents,
                                                 verified=verified, ancestors=ancestors)
    changed = changed_since(
        root, deadline, head,
        [*((base, paths) for _, paths, base, _ in card_refs),
         *((doc_bases[doc], {p for _, p, ok in refs if ok and not p.endswith(".md")})
           for doc, (refs, _) in documents.items() if refs)],
        [*((doc_bases[doc], {p for _, p, ok in refs if not ok and not p.endswith(".md")})
           for doc, (refs, _) in documents.items() if refs)],
    )
    drift = [(doc, title, path) for doc, (refs, _) in documents.items()
             for exact, suffix in (changed.get(doc_bases[doc], ((), ())),)
             for title, path, ok in refs if not path.endswith(".md") and path in (exact if ok else suffix)]
    cards = [(name, sorted(touched), invalid) for name, paths, base, invalid in card_refs
             for touched in (paths.intersection(changed.get(base, ((), ()))[0]),) if invalid or touched]
    return cards, drift, invalid_docs, documents, doc_bases, sizes, entries, unreadable, head


def last_lint_commit(root, deadline, *, head=None):
    """Find the most recent commit on HEAD whose subject starts with docs(lint):."""
    head = git_head(root, deadline) if head is None else head
    if not head:
        return None
    for row in git_text(root, deadline, "log", "--fixed-strings", f"--grep={LINT_SUBJECT}",
                        "--format=%H%x00%s", head).splitlines():
        check_time(deadline)
        commit, _, subject = row.partition("\0")
        if subject.startswith(LINT_SUBJECT):
            return commit
    return None


def recent_archives(root, deadline, *, top=None, head=None):
    names = {task["name"] for task in archived_tasks(root, deadline=deadline)}
    if len(names) < ARCHIVE_THRESHOLD or (git_root(root, deadline) if top is None else top) is None:
        return len(names)
    if not (commit := last_lint_commit(root, deadline, head=head)):
        return len(names)
    for item in git_text(root, deadline, "ls-tree", "-rz", commit, "--", str(ARCHIVE)).split("\0"):
        check_time(deadline)
        meta, _, name = item.partition("\t")
        path = PurePosixPath(name)
        if meta.startswith("100") and path.name == "spec.md" and path.parent.parent == ARCHIVE:
            names.discard(path.parent.name)
    return len(names)


def commit_doc_stats(root, deadline, commit, prefix=""):
    """Measure committed blob total bytes of long-term docs and core judgment card count at a commit."""
    total_bytes, has_table = 0, False
    for item in git_text(root, deadline, "ls-tree", "-rz", "--long", commit, "--", "AGENTS.md", "docs").split("\0"):
        check_time(deadline)
        meta, sep, name = item.partition("\t")
        parts = meta.split()
        if not sep or not name or len(parts) < 4 or not parts[0].startswith("100") or parts[1] != "blob" or not parts[3].isdigit():
            continue
        if name == "AGENTS.md" or (name.startswith("docs/") and name.endswith(".md")):
            total_bytes += int(parts[3])
            has_table = has_table or name == CORE_TABLE
    text = git_text(root, deadline, "show", f"{commit}:{prefix}{CORE_TABLE}") if has_table else None
    return total_bytes, len(core_judgment_entries(root, deadline, text=text)) if text is not None else 0


def lint_trend(root, deadline, *, top=None, head=None, lint_commit=_UNSET):
    """Compare committed blob bytes and card count between the latest docs(lint): commit and HEAD."""
    top = git_root(root, deadline) if top is None else top
    head = (git_head(root, deadline) if head is None else head) if top is not None else ""
    if not head:
        return [f"总字节: 0（尚无 {LINT_SUBJECT} 提交，按已提交内容计）", "判断表卡片: 0"]
    prefix = git_prefix(root, deadline, top)
    now_bytes, now_cards = commit_doc_stats(root, deadline, head, prefix=prefix)
    commit = last_lint_commit(root, deadline, head=head) if lint_commit is _UNSET else lint_commit
    if not commit:
        return [f"总字节: {now_bytes}（尚无 {LINT_SUBJECT} 提交，按已提交内容计）", f"判断表卡片: {now_cards}"]
    prev_bytes, prev_cards = (now_bytes, now_cards) if commit == head else commit_doc_stats(root, deadline, commit, prefix=prefix)
    lines = [
        f"总字节: {prev_bytes} → {now_bytes}（{now_bytes - prev_bytes:+d}，相对 {commit[:7]}，按已提交内容计）",
        f"判断表卡片: {prev_cards} → {now_cards}（{now_cards - prev_cards:+d}）",
    ]
    if now_cards <= prev_cards and now_bytes > prev_bytes:
        lines.append("膨胀: 卡片数没涨而文档字节在涨")
    return lines


def rework_signals(root, deadline, *, top=None, head=None, lint_commit=_UNSET):
    """Find reverts and non-markdown code/test files hit by >=2 fix commits since the latest docs(lint):."""
    top = git_root(root, deadline) if top is None else top
    head = (git_head(root, deadline) if head is None else head) if top is not None else ""
    if not head:
        return []
    commit = last_lint_commit(root, deadline, head=head) if lint_commit is _UNSET else lint_commit
    if commit == head:
        return []
    rev_args = (f"{commit}..{head}",) if commit else ("-n", str(REWORK_FALLBACK_COMMITS), head)
    output = git_text(root, deadline, "--literal-pathspecs", "log", "--topo-order", "--no-merges",
                      "--relative", "--no-renames", "--format=%x00%H%x1f%s", "--name-only", "-z", *rev_args)
    commits, fields = [], iter(output.split("\0"))
    for field in fields:
        check_time(deadline)
        if not field:
            if header := next(fields, None):
                sha, _, subject = header.partition("\x1f")
                commits.append((sha, subject.rstrip("\r\n"), []))
        elif commits:
            files = commits[-1][2]
            files.append(field if files else field.removeprefix("\n"))
    reverts, fix_hits = [], defaultdict(list)
    for sha, subject, files in commits:
        check_time(deadline)
        short = sha[:7]
        if REVERT_SUBJECT.match(subject):
            reverts.append(f"回退: {short} {subject}")
        elif FIX_SUBJECT.match(subject):
            for path in dict.fromkeys(files):
                if not path or path.lower().endswith(".md"):
                    continue
                if any(excluded_dir(part) for part in PurePosixPath(path).parts[:-1]):
                    continue
                fix_hits[path].append(short)
    repeated = []
    for path, shas in sorted(fix_hits.items(), key=lambda item: (-len(item[1]), item[0])):
        if len(shas) < REWORK_FIX_THRESHOLD:
            continue
        shown_shas = ", ".join(shas[:REWORK_SHA_LIMIT]) + ("…" if len(shas) > REWORK_SHA_LIMIT else "")
        repeated.append(f"反复修复: {path}（{len(shas)} 次 fix: {shown_shas}）")
    return [*reverts, *repeated]


def last_lint_observations(root, deadline, *, top=None, head=None, lint_commit=_UNSET):
    """Read unfenced 观察: lines from the latest docs(lint): commit body for cross-lint relay."""
    top = git_root(root, deadline) if top is None else top
    head = (git_head(root, deadline) if head is None else head) if top is not None else ""
    if not head:
        return []
    commit = last_lint_commit(root, deadline, head=head) if lint_commit is _UNSET else lint_commit
    if not commit:
        return []
    body = git_text(root, deadline, "show", "-s", "--format=%b", commit)
    items = []
    for line, fenced in markdown_fences(body.splitlines()):
        check_time(deadline)
        if fenced:
            continue
        if match := OBSERVATION_LINE.match(line):
            text = match[1].strip()
            if text and text not in ("无", "无。"):
                items.append(text)
    return items


def link_exists(root, doc_path, raw_path):
    """Check whether a relative or repo-root link points to an existing file or directory inside root."""
    outside = False
    for item in dict.fromkeys((raw_path, unquote(raw_path))):
        if "\x00" in item:
            continue
        status, resolved = resolve_project_path(root, (root / item.lstrip("/")) if item.startswith("/") else (doc_path.parent / item))
        if status == "outside":
            outside = True
        elif status == "ok":
            try:
                if resolved.is_dir() if item.endswith("/") else (resolved.is_file() or resolved.is_dir()):
                    return "ok"
            except OSError:
                pass
    return "outside" if outside else "missing"


def broken_links(root, deadline):
    """Check single-line Markdown relative file links across AGENTS.md and docs/."""
    root, broken, seen = Path(root).resolve(), [], set()
    for relative in document_files(root, deadline):
        check_time(deadline)
        _, doc = inspect_project_file(root, relative)
        if doc is None:
            continue
        try:
            text = read_no_follow(doc)
        except TimeoutError:
            raise
        except (OSError, UnicodeError, RuntimeError, ValueError):
            continue
        title = ""
        for line, fenced in markdown_fences(text.splitlines()):
            check_time(deadline)
            if fenced:
                continue
            if heading := HEADING.fullmatch(line):
                title = heading[1]
            masked = CODE_SPAN.sub(lambda match: " " * len(match.group(0)), line)
            for match in MD_LINK.finditer(masked):
                raw = match.group(1).strip()
                target = raw[1:raw.find(">")].strip() if raw.startswith("<") and ">" in raw else (raw.split(None, 1)[0] if raw else "")
                if not target or target.startswith("//") or LINK_SCHEME.match(target):
                    continue
                path_part = target.partition("#")[0].partition("?")[0]
                if not path_part or (relative, title, target) in seen:
                    continue
                if (status := link_exists(root, doc, path_part)) != "ok":
                    seen.add((relative, title, target))
                    broken.append((relative, title, f"{target}（{'越出项目根' if status == 'outside' else '文件不存在'}）"))
    return broken


def open_pending_items(entries, deadline):
    """List core judgment cards whose 待收口 field is not 无, with item counts."""
    pending = []
    for name, _, section in entries:
        check_time(deadline)
        opened = [item for item in parse_section_fields(section)[1].get("待收口", ()) if item not in ("无", "无。")]
        if opened:
            pending.append(f"{name}（{len(opened)} 条）")
    return pending


def large_outside_markdown(root, deadline, *, top=None):
    """List tracked .md files > 8192 bytes outside AGENTS.md, docs/, and excluded directories."""
    root = Path(root).resolve()
    if (git_root(root, deadline) if top is None else top) is None:
        return []
    found = []
    for name in tracked_files(root, deadline):
        check_time(deadline)
        parts = name.split("/")
        if not name.endswith(".md") or name == "AGENTS.md" or parts[0] == "docs" or not OUTSIDE_DOC_EXCLUDED.isdisjoint(parts[:-1]):
            continue
        status, path = inspect_project_file(root, name)
        if status != "ok":
            continue
        try:
            if (size := path.stat().st_size) > LARGE_DOC_BYTES:
                found.append((size, name))
        except OSError:
            pass
    return [f"{size} 字节  {name}" for size, name in sorted(found, key=lambda item: (-item[0], item[1]))]


def similar_modules(root, deadline):
    """Compare same-name source modules in separate directory branches by alphanumeric line overlap."""
    if git_root(root, deadline) is None:
        return []
    groups = defaultdict(list)
    for name in sorted(set(git_text(root, deadline, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0"))):
        check_time(deadline)
        if code_file(name) and (path := inspect_project_file(root, name)[1]) is not None:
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
                counts = Counter(s for line in read_no_follow(path).splitlines()
                                 if (s := line.strip()) and any(c.isalnum() for c in s))
            except (OSError, UnicodeError):
                continue
            if sum(counts.values()) >= SIMILAR_MIN_SHARED:
                lines[path] = counts
        for left, right in combinations(lines, 2):
            check_time(deadline)
            if left.parent.is_relative_to(right.parent) or right.parent.is_relative_to(left.parent):
                continue
            shared = sum((lines[left] & lines[right]).values())
            if shared >= SIMILAR_MIN_SHARED and 5 * shared >= 2 * (sum(lines[left].values()) + sum(lines[right].values())):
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
    worktree = git_root(cwd, deadline)
    if worktree is not None and not root.is_relative_to(worktree):
        root = worktree
    root = Path(root).resolve()
    top = worktree if worktree is not None and root.is_relative_to(worktree) else None
    cards, drift, invalid_docs, *_, head = document_checks(root, deadline, top=top)
    same = Path(task_root).resolve() == root
    archived = recent_archives(task_root, deadline, top=top if same else None, head=head if same else None)
    lines = []
    if cards:
        lines.append(f"[harness] 待核卡(共 {len(cards)} 张):" + ";".join(shown(card_line(c)) for c in cards[:LIST_LIMIT]))
    if drift:
        lines.append(f"[harness] 点名了改过文件的文档(共 {len(drift)} 条):" + ";".join(shown(citation_line(r)) for r in drift[:LIST_LIMIT]))
    if invalid_docs:
        lines.append(f"[harness] 文档核对无效(共 {len(invalid_docs)} 份):" + ";".join(shown(d) for d in invalid_docs[:LIST_LIMIT]))
    if archived >= ARCHIVE_THRESHOLD:
        lines.append(f"[harness] 该跑文档 lint:上次 lint 以来新归档 {archived} 个 Task;归档后派一个代理照 "
                     "docs/rules/harness.md「文档 lint」跑一轮,先跑 python3 .claude/hooks/doc_sync.py lint。")
    check_time(deadline)
    return "\n".join(lines)


def lint(root):
    deadline = time.monotonic() + LINT_BUDGET
    root = Path(root).resolve()
    top = git_root(root, deadline)
    cards, drift, invalid_docs, documents, doc_bases, sizes, entries, unreadable, head = document_checks(root, deadline, top=top)
    head = (git_head(root, deadline) if head is None else head) if top is not None else ""
    lint_commit = last_lint_commit(root, deadline, head=head) if head else None
    missing = missing_citations(root, deadline, documents, doc_bases)
    shape, orphans = table_issues(root, entries=entries, deadline=deadline)
    absent = [(CORE_TABLE, name, path) for name, refs, _ in entries for path in dict(refs) if missing_file(root, path)]
    groups = (
        ("待核卡", map(card_line, cards)),
        ("文档漂移", map(citation_line, drift)),
        ("文档核对无效", invalid_docs),
        ("找不到的路径", map(citation_line, [*absent, *missing])),
        ("读不了的文档", unreadable),
        ("断开的链接", map(citation_line, broken_links(root, deadline))),
        ("判断表形状", (f"{name}: {' / '.join(issues)}" for name, issues in shape)),
        ("未清待收口", open_pending_items(entries, deadline)),
        ("孤儿详情", (f"{path}: {reason}" for path, reason in orphans)),
        ("兄弟目录同名相似模块", similar_modules(root, deadline)),
        ("文档字节", (f"{size} 字节  {path}" for path, size in sizes.items())),
        ("较上次 lint", lint_trend(root, deadline, top=top, head=head, lint_commit=lint_commit)),
        ("docs 外的大 Markdown", large_outside_markdown(root, deadline, top=top)),
        ("返工线索", rework_signals(root, deadline, top=top, head=head, lint_commit=lint_commit)),
    )
    output = []
    for heading, items in groups:
        check_time(deadline)
        lines = [shown(item) for item in items]
        output.extend([f"{heading}（{len(lines)}）", *(f"  {line}" for line in lines)])
    observations = [shown(item) for item in last_lint_observations(root, deadline, top=top, head=head, lint_commit=lint_commit)]
    obs_note = f"，超上限 {OBSERVATION_LIMIT} 条，请晋升或淘汰" if len(observations) > OBSERVATION_LIMIT else ""
    output.extend([f"上次观察（{len(observations)}{obs_note}）", *(f"  {line}" for line in observations)])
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
