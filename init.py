#!/usr/bin/env python3
"""给一个项目装 harness。用法:python3 init.py <目标目录> [--no-skill] [--with-ratchet] [--with-ci] [--with-ast-grep] [--with-tach] [--with-depcruise]
更新 vendored matt 原件:python3 init.py --update-matt

先全量预检,任何冲突就一个字节都不写、退出 1;重复跑是安全的(已装好的部分原样保留)。
装的东西:
  AGENTS.md(来自 templates/AGENTS.md;已有就保留,提示手动加路由行)+ CLAUDE.md 符号链接
  docs/rules/harness.md(复制)、docs/rules/core-judgments.md(空的核心判断表;已有就保留)、docs/rules/architecture.md(空总图;已有就保留)、.scratch/.gitkeep
  七个 hook 脚本(session_start.py、stop_guard.py、stop_evidence.py、judgment_twins.py、doc_sync.py、judgments.py、ratchet_guard.py)复制到 .claude/hooks/,.codex/hooks 做符号链接指过去
  .claude/settings.json 与 .codex/hooks.json 追加 SessionStart / Stop 两条 hook,
  Claude 用 "$CLAUDE_PROJECT_DIR"/.claude/hooks/…,Codex 用 .codex/hooks/…(从项目根启动);已有配置只追加不改其他键
  .gitignore 追加 .scratch/.session
  vendor/matt/ 下的八个 skill 原样复制到 .agents/skills/,.claude/skills/ 做符号链接;--no-skill 跳过
  可选门禁脚手架(均为已有即保留):
    --with-ratchet    安装 .guard/ratchet.json、tests/invariants/README.md 与 .github/workflows/guardrails.yml
    --with-ci         安装 .github/workflows/guardrails.yml
    --with-ast-grep   安装 sgconfig.yml、rules/no-bare-except.yml 与 CI workflow
    --with-tach       安装 tach.toml 与 CI workflow
    --with-depcruise  安装 .dependency-cruiser.cjs 与 CI workflow
冲突的定义:同名文件已存在且内容不同,或该位置类型不对(该是链接的不是链接、链接指错)。处理冲突要人看 diff 后自己删,init 不覆盖。
Codex 的 hook 要先被信任:init 会按 Codex 的算法算出两条信任条目并打印,追加到 ~/.codex/config.toml 即可;
或者在目标目录进 codex 交互界面跑一次 /hooks。
"""

import filecmp
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dsh.cc_hooks import trusted_project

HARNESS = Path(__file__).resolve().parent
HOOKS = ("session_start.py", "stop_guard.py", "stop_evidence.py", "judgment_twins.py", "doc_sync.py", "judgments.py", "ratchet_guard.py")
CODEX_HOOK_DIR = ".codex/hooks"
CODEX_HOOK_CONFIG = CODEX_HOOK_DIR + ".json"
HOOK_CONFIGS = (
    (".claude/settings.json", '"$CLAUDE_PROJECT_DIR"/.claude/hooks'),
    (CODEX_HOOK_CONFIG, CODEX_HOOK_DIR),
)
ROUTING_TABLE_TITLE = "路由表"
MATT_UPSTREAM = "https://github.com/mattpocock/skills"
MATT_VENDOR = Path("vendor/matt")
MATT_SKILLS = ("grill-with-docs", "grilling", "domain-modeling", "to-spec", "to-tickets",
               "setup-matt-pocock-skills", "improve-codebase-architecture", "codebase-design")
MATT_SETUP = "在项目里手敲 /setup-matt-pocock-skills,issue tracker 选本地 markdown"
GITIGNORE_LINE = ".scratch/.session"
CORE_JUDGMENTS = "docs/rules/core-judgments.md"
CORE_MARKER = "<!-- 以上是空表"
ARCHITECTURE = "docs/rules/architecture.md"
ARCHITECTURE_MARKER = "<!-- 空总图到此为止 -->"
KNOWN_FLAGS = frozenset({
    "--no-skill",
    "--with-ratchet",
    "--with-ci",
    "--with-ast-grep",
    "--with-tach",
    "--with-depcruise",
})


def routing_heading(lines):
    return next((i for i, line in enumerate(lines) if re.fullmatch(r"#{1,6}\s+路由表\s*", line)), None)


def fixed_routing_table():
    """Extract the fixed harness routes from the installation template."""
    lines = (HARNESS / "templates/AGENTS.md").read_text(encoding="utf-8").splitlines()
    heading = routing_heading(lines)
    if heading is None:
        raise ValueError("templates/AGENTS.md 缺少路由表")
    table = []
    for line in lines[heading + 1:]:
        if not line.strip() and not table:
            continue
        if not line.startswith("|"):
            if table:
                break
            continue
        if "[示例：" not in line and "[占位：" not in line:
            table.append(line)
    if len(table) < 3 or "docs/rules/harness.md" not in "\n".join(table):
        raise ValueError("templates/AGENTS.md 的固定路由行不完整")
    return lines[heading] + "\n\n" + "\n".join(table) + "\n"


def route_cells(row):
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def empty_core_judgments():
    """从 templates/core-judgments.md 取空表:标记行之前的说明,不带格式说明与示例。"""
    text = (HARNESS / "templates" / "core-judgments.md").read_text(encoding="utf-8")
    head, marker, _ = text.partition(CORE_MARKER)
    if not marker or not head.strip() or any(line.startswith("## ") for line in head.splitlines()):
        raise ValueError("templates/core-judgments.md 没有空表标记或空表带了二级标题")
    return head.rstrip() + "\n"


def empty_architecture():
    """从总图模板取标记前的空白项目页,不安装格式说明与示例。"""
    text = (HARNESS / "templates" / "architecture.md").read_text(encoding="utf-8")
    head, marker, _ = text.partition(ARCHITECTURE_MARKER)
    if not marker or not head.strip() or any(line.startswith("## ") for line in head.splitlines()):
        raise ValueError("templates/architecture.md 没有空总图标记或空总图带了二级标题")
    return head.rstrip() + "\n"


def hook_entries(prefix):
    return {
        "SessionStart": [{"hooks": [{"type": "command", "timeout": 10,
                                     "command": f"python3 {prefix}/{HOOKS[0]}"}]}],
        "Stop": [{"hooks": [{"type": "command", "timeout": 10,
                             "command": f"python3 {prefix}/{HOOKS[1]}"}]}],
    }


def missing_hooks(path, prefix):
    """返回还没登记的 (event, groups);全部已登记则为空。"""
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    hooks = data.get("hooks", {})
    out = []
    for event, groups in hook_entries(prefix).items():
        wanted = groups[0]["hooks"][0]["command"]
        if not any(h.get("command") == wanted for g in hooks.get(event, []) for h in g.get("hooks", [])):
            out.append((event, groups))
    return out


EVENT_KEY = {"SessionStart": "session_start", "Stop": "stop"}


def codex_trust_entries(hooks_json_path):
    """复现 Codex(rust-v0.153.4)hook_hash:归一化定义 → 规范 JSON → sha256。"""
    data = json.loads(Path(hooks_json_path).read_text(encoding="utf-8"))
    out = []
    for event, groups in data.get("hooks", {}).items():
        for gi, group in enumerate(groups):
            for hi, hd in enumerate(group.get("hooks", [])):
                handler = {"async": hd.get("async", False), "command": hd["command"],
                           "type": hd.get("type", "command")}
                if "timeout" in hd:
                    handler["timeout"] = hd["timeout"]
                ident = {"event_name": EVENT_KEY.get(event, event), "hooks": [handler]}
                if group.get("matcher") is not None:
                    ident["matcher"] = group["matcher"]
                canonical = json.dumps(ident, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                out.append((f"{hooks_json_path}:{EVENT_KEY.get(event, event)}:{gi}:{hi}", f"sha256:{digest}"))
    return out


def merge_hooks(path, prefix):
    todo = missing_hooks(path, prefix)
    if not todo:
        return path
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    hooks = data.setdefault("hooks", {})
    for event, groups in todo:
        hooks.setdefault(event, []).extend(groups)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def same_tree(a, b):
    cmp = filecmp.dircmp(a, b)
    if cmp.left_only or cmp.right_only or cmp.common_funny:
        return False
    _, different, errors = filecmp.cmpfiles(a, b, cmp.common_files, shallow=False)
    if different or errors:
        return False
    return all(same_tree(Path(a) / d, Path(b) / d) for d in cmp.common_dirs)


def matt_skill_paths():
    for name in MATT_SKILLS:
        agent = f".agents/skills/{name}"
        yield HARNESS / MATT_VENDOR / name, agent, f".claude/skills/{name}", f"../../{agent}"


def update_matt():
    vendor = HARNESS / MATT_VENDOR
    with tempfile.TemporaryDirectory(prefix="harness-matt-clone-") as clone_tmp:
        clone = Path(clone_tmp) / "skills"
        subprocess.run(["git", "clone", "--depth", "1", MATT_UPSTREAM, str(clone)],
                       check=True, capture_output=True, text=True, timeout=120)
        commit = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"],
                                check=True, capture_output=True, text=True, timeout=10).stdout.strip()
        with tempfile.TemporaryDirectory(prefix=".matt-update-", dir=vendor.parent) as swap_tmp:
            staging, backup = Path(swap_tmp) / "new", Path(swap_tmp) / "old"
            staging.mkdir()
            backup.mkdir()
            for name in MATT_SKILLS:
                candidates = list((clone / "skills").rglob(f"{name}/SKILL.md"))
                if len(candidates) != 1:
                    raise ValueError(f"上游须恰有一份 {name}/SKILL.md，找到 {len(candidates)} 份")
                source = candidates[0].parent
                if source.is_symlink() or any(path.is_symlink() for path in source.rglob("*")):
                    raise ValueError(f"上游 {name} 含符号链接")
                shutil.copytree(source, staging / name)
            license_file = clone / "LICENSE"
            if license_file.is_symlink() or not license_file.is_file():
                raise ValueError("上游 LICENSE 缺失或类型不对")
            shutil.copy2(license_file, staging / "LICENSE")
            (staging / "SOURCE").write_text(f"{MATT_UPSTREAM}\n{commit}\n", encoding="utf-8")
            replace_matt_files(vendor, staging, backup)
    return commit


def replace_matt_files(vendor, staging, backup):
    """Publish the staged set, restoring originals if replacement is interrupted by an exception."""
    installed, saved = [], []
    try:
        for name in (*MATT_SKILLS, "LICENSE", "SOURCE"):
            target = vendor / name
            if target.exists() or target.is_symlink():
                target.rename(backup / name)
                saved.append(name)
            (staging / name).rename(target)
            installed.append(name)
    except BaseException:
        for name in reversed(installed):
            (vendor / name).rename(staging / name)
        for name in reversed(saved):
            (backup / name).rename(vendor / name)
        raise


class Plan:
    def __init__(self, target):
        self.t = target
        self.actions, self.conflicts, self.kept, self.notes = [], [], [], []

    def copy(self, src, rel):
        dst = self.t / rel
        if dst.is_symlink() or dst.exists():
            if dst.is_file() and not dst.is_symlink() and filecmp.cmp(src, dst, shallow=False):
                self.kept.append(rel)
            else:
                self.conflicts.append(f"{rel} 已存在且内容不同或类型不对")
            return
        self.actions.append((rel, lambda: (dst.parent.mkdir(parents=True, exist_ok=True), shutil.copy(src, dst))))

    def link(self, rel, to):
        dst = self.t / rel
        if dst.is_symlink():
            if os.readlink(dst) == to:
                self.kept.append(f"{rel} -> {to}")
            else:
                self.conflicts.append(f"{rel} 已是符号链接但指向 {os.readlink(dst)},应为 {to}")
        elif dst.exists():
            self.conflicts.append(f"{rel} 已存在且不是符号链接")
        else:
            self.actions.append((f"{rel} -> {to}", lambda: (dst.parent.mkdir(parents=True, exist_ok=True), dst.symlink_to(to))))

    def write_if_missing(self, rel, text):
        dst = self.t / rel
        if dst.exists() or dst.is_symlink():
            self.kept.append(rel)
        else:
            self.actions.append((rel, lambda: (dst.parent.mkdir(parents=True, exist_ok=True), dst.write_text(text, encoding="utf-8"))))

    def copytree(self, src, rel):
        dst = self.t / rel
        if src.is_symlink() or not src.is_dir():
            self.conflicts.append(f"缺少 skill 源目录: {src}")
            return
        if dst.is_symlink() or dst.exists():
            if dst.is_dir() and not dst.is_symlink() and same_tree(src, dst):
                self.kept.append(rel + "/")
            else:
                self.conflicts.append(f"{rel}/ 已存在且内容不同或类型不对")
            return
        self.actions.append((rel + "/", lambda: shutil.copytree(src, dst)))

    def config(self, rel, prefix):
        dst = self.t / rel
        if dst.is_symlink() or (dst.exists() and not dst.is_file()):
            self.conflicts.append(f"{rel} 类型不对")
            return
        if dst.is_file():
            try:
                json.loads(dst.read_text(encoding="utf-8"))
            except ValueError:
                self.conflicts.append(f"{rel} 不是合法 JSON")
                return
        if dst.is_file() and not missing_hooks(dst, prefix):
            self.kept.append(rel)
        else:
            self.actions.append((rel, lambda: merge_hooks(dst, prefix)))


def build_plan(
    target,
    with_skill,
    with_ratchet=False,
    *,
    with_ci=False,
    with_ast_grep=False,
    with_tach=False,
    with_depcruise=False,
):
    p = Plan(target)
    agents = target / "AGENTS.md"
    if agents.is_symlink() or (agents.exists() and not agents.is_file()):
        p.conflicts.append("AGENTS.md 类型不对")
    elif agents.exists():
        try:
            rows = [line for line in fixed_routing_table().splitlines() if line.startswith("|")][2:]
        except (OSError, ValueError) as exc:
            p.conflicts.append(f"无法从 templates/AGENTS.md 读取固定路由表: {exc}")
        else:
            routes = "」、一行「".join(" → ".join(route_cells(row)) for row in rows)
            p.kept.append(f"AGENTS.md(保留你的;路由表里要有一行「{routes}」,照 templates/AGENTS.md 抄)")
    else:
        p.copy(HARNESS / "templates" / "AGENTS.md", "AGENTS.md")
    p.link("CLAUDE.md", "AGENTS.md")
    p.copy(HARNESS / "docs" / "rules" / "harness.md", "docs/rules/harness.md")
    p.write_if_missing(CORE_JUDGMENTS, empty_core_judgments())
    p.write_if_missing(ARCHITECTURE, empty_architecture())
    p.write_if_missing(".scratch/.gitkeep", "")
    for name in HOOKS:
        p.copy(HARNESS / ".claude" / "hooks" / name, f".claude/hooks/{name}")
    p.link(CODEX_HOOK_DIR, "../.claude/hooks")
    for rel, prefix in HOOK_CONFIGS:
        p.config(rel, prefix)
    gi = target / ".gitignore"
    if gi.is_symlink() or (gi.exists() and not gi.is_file()):
        p.conflicts.append(".gitignore 类型不对")
    elif not gi.exists() or GITIGNORE_LINE not in gi.read_text(encoding="utf-8").splitlines():
        def append():
            with gi.open("a", encoding="utf-8") as f:
                f.write(GITIGNORE_LINE + "\n")
        p.actions.append((f".gitignore(+{GITIGNORE_LINE})", append))
    else:
        p.kept.append(".gitignore")
    if with_ratchet:
        p.write_if_missing(".guard/ratchet.json", (HARNESS / "templates" / "ratchet.json").read_text(encoding="utf-8"))
        p.write_if_missing("tests/invariants/README.md", (HARNESS / "templates" / "invariants-README.md").read_text(encoding="utf-8"))
    if with_ast_grep:
        p.write_if_missing("sgconfig.yml", (HARNESS / "templates" / "stacks" / "sgconfig.yml").read_text(encoding="utf-8"))
        p.write_if_missing("rules/no-bare-except.yml", (HARNESS / "templates" / "stacks" / "rules" / "no-bare-except.yml").read_text(encoding="utf-8"))
    if with_tach:
        p.write_if_missing("tach.toml", (HARNESS / "templates" / "stacks" / "tach.toml").read_text(encoding="utf-8"))
    if with_depcruise:
        p.write_if_missing(".dependency-cruiser.cjs", (HARNESS / "templates" / "stacks" / "dependency-cruiser.cjs").read_text(encoding="utf-8"))
    if with_ci or with_ratchet or with_ast_grep or with_tach or with_depcruise:
        p.write_if_missing(".github/workflows/guardrails.yml", (HARNESS / "templates" / "guardrails-ci.yml").read_text(encoding="utf-8"))
    if with_skill:
        for source, agent, claude, target_link in matt_skill_paths():
            p.copytree(source, agent)
            p.link(claude, target_link)
    return p


def main(argv):
    if argv == ["--update-matt"]:
        try:
            commit = update_matt()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"更新 matt skill 失败: {getattr(error, 'stderr', None) or error}", file=sys.stderr)
            return 1
        print(f"已更新 vendor/matt 至 {commit}")
        return 0
    args = [a for a in argv if not a.startswith("-")]
    flags = {a for a in argv if a.startswith("-")}
    unknown_flags = flags - KNOWN_FLAGS - {"--help", "-h", "--update-matt"}
    if len(args) != 1 or flags & {"--help", "-h", "--update-matt"} or unknown_flags:
        if unknown_flags:
            print(f"未知选项: {' '.join(sorted(unknown_flags))}", file=sys.stderr)
        print(__doc__)
        return 0 if flags & {"--help", "-h"} and not unknown_flags else 1
    target = Path(args[0]).resolve()
    if not target.is_dir():
        print(f"目标目录不存在:{target}")
        return 1
    plan = build_plan(
        target,
        "--no-skill" not in flags,
        with_ratchet="--with-ratchet" in flags,
        with_ci="--with-ci" in flags,
        with_ast_grep="--with-ast-grep" in flags,
        with_tach="--with-tach" in flags,
        with_depcruise="--with-depcruise" in flags,
    )
    if plan.conflicts:
        print(f"拒绝,未写入任何文件。{target} 里有 {len(plan.conflicts)} 处冲突:")
        for c in plan.conflicts:
            print(f"  ! {c}")
        return 1
    for label, fn in plan.actions:
        fn()
    print(f"{target}:")
    for label, _ in plan.actions:
        print(f"  + {label}")
    for k in plan.kept:
        print(f"  = {k}")
    print("Codex 侧还要信任这两条 hook。把下面追加到 ~/.codex/config.toml(或在该目录进 codex 跑一次 /hooks):")
    for key, digest in codex_trust_entries(target / CODEX_HOOK_CONFIG):
        print(f'[hooks.state."{key}"]\ntrusted_hash = "{digest}"')
    print("DSH: 按 docs/rules/harness.md「安装与升级」配置全局 Claude Code hook 调度器。")
    if not trusted_project(target):
        print("该项目尚未获 Claude Code 信任，DSH 调度器会跳过它的项目 hooks；先在目标目录完成 Claude Code 信任确认。")
    if not any(k.startswith("AGENTS.md") for k in plan.kept):
        print("然后打开 AGENTS.md 填全项目硬规则与路由表。")
    if "--no-skill" not in flags:
        print(MATT_SETUP)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
