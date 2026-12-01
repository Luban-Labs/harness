# Claude Code 与 Codex 宿主平台事实参考

<!-- 核对: 43e4d2e -->

仅记录仍约束本仓库现行代码的外部宿主平台事实，一条一行带出处。DSH 与 CC 桥接专项核对见 `dsh/research_evidence.md`。

## Codex

- **hook 信任哈希算法**（约束 `init.py:codex_trust_entries`、`migrate_trellis.py:_trust_entries`）：Codex `rust-v0.153.4` 的 `hook_hash` 对归一化结构 `{"event_name", "hooks": [{"async", "command", "timeout"?, "type"}], "matcher"?}` 做键排序紧凑 JSON 后取 `sha256`；信任条目写在 `~/.codex/config.toml` 的 `[hooks.state."<hooks.json路径>:<event_key>:<group_idx>:<hook_idx>"]`，改脚本内容不改哈希，改 `command` 或 `timeout` 须重信（出处：Codex `rust-v0.153.4` 反算与 `tests/test_init.py` 对照向量，2026-09-10）。
- **hooks 与 AGENTS.md 加载**（约束 `init.py:build_plan`、`migrate_trellis.py:_plan_configs`）：Codex ≥0.153 从项目根到当前目录加载 `.codex/hooks.json` 且从项目根启动，命令用相对路径 `.codex/hooks/...`；`AGENTS.md` 以 `.git` 为根从项目根到当前目录逐级拼接、允许符号链接，默认总预算 `project_doc_max_bytes` 为 32 KiB（出处：Codex 源码 `codex-rs/core/src/agents_md.rs`、`8db955a^:docs/decisions.md` 与 `.scratch/archive/harness-v1/spec.md`，2026-09-10）。
- **Stop 输出协议**（约束 `.claude/hooks/stop_guard.py:output_message`）：Codex Stop 载荷含 `turn_id` 且输出不支持 `hookSpecificOutput`，提醒/阻断须返回顶层 `{"decision": "block", "reason": ...}`（出处：Codex 实测与 `8db955a^:docs/decisions.md`，2026-10-22）。
- **会话记录与回合事件**（约束 `.claude/hooks/session_start.py:record_stamp`、`.claude/hooks/stop_evidence.py:turn_boundary`）：Codex 无运行中会话进程登记文件，看板按 `~/.codex/sessions/**/rollout-*<UUID>*.jsonl` 的 mtime 判活（10 小时以内在做、以上断了，不推断挂着）；rollout 中新回合事件为 `type="event_msg"` + `payload.type="task_started"`，文件改动完成为 `payload.type="item_completed"` + `item.type="FileChange"`；压缩走 `PreCompact`/`PostCompact` 不经 `SessionStart`（出处：真实 Codex rollout 核实与 `8db955a^:docs/decisions.md`，2026-09-10/10-24/10-25）。

## Claude Code

- **运行中会话进程登记与日志目录**（约束 `.claude/hooks/session_start.py:claim_states`、`record_stamp`）：Claude Code 为每个运行中会话在 `~/.claude/sessions/<pid>.json` 登记 `pid`、`sessionId`、`procStart` 与 `updatedAt`，看板用 `kill(pid, 0)` 与 `ps -o lstart=` 核对进程存活；会话日志在 `~/.claude/projects/<编码cwd>/<session_id>.jsonl`，目录编码对应创建时 cwd 而非当前 cwd（出处：本机 CC 实测与 `8db955a^:docs/decisions.md`，2026-10-24）。
- **Stop 载荷与回合结束标记**（约束 `.claude/hooks/stop_guard.py:task_reminder`、`.claude/hooks/stop_evidence.py:turn_boundary`）：Stop 输入提供 `background_tasks`、`session_crons`（区分真停与等后台）与 `stop_hook_active`（防二次循环）；回合结束（Stop 跑完后）写 `type="system"` 且 `subtype` 为 `stop_hook_summary` 或 `turn_duration`，中途 `<task-notification>`、同伴消息与压缩摘要均为 `type="user"`（出处：真实 CC transcript 核实与 `8db955a^:docs/decisions.md`，2026-10-22/10-25）。
- **压缩事件与规则加载**（约束 `.claude/hooks/session_start.py:main`、`tests/test_core_judgments.py`）：Claude Code 压缩（`source="compact"`）仍触发 `SessionStart` hook；`.claude/rules/` 的 `paths:` 自动加载仅 Claude Code 支持（出处：CC 实测与 `8db955a^:docs/decisions.md`，2026-09-10）。

## 实测基线

- **看板 10 小时静默阈值**（约束 `.claude/hooks/session_start.py:claim_state`）：「在做」与「挂着/断了」分界为 36000 秒（10 小时），依据 2026-10-24 对 454 次活会话安静等后台间隔的实测（中位 14 分、p90 52 分、p99 4.5 小时、最长 9.8 小时）（出处：`8db955a^:docs/decisions.md`，2026-10-24）。

## Trellis 迁移输入契约与上游许可

- **Trellis `task.json.status` 落盘值**（约束 `migrate_trellis.py:STATUS_DEST`、`_read_task`）：落盘状态仅 `planning`、`in_progress`、`completed` 三种（`completed` 仅在 `cmd_archive` 归档时写入）；`no_task`、`task_error`、`stale_*` 仅为运行时合成伪状态、从不落盘，迁移器拒绝这三者以外的未知状态（出处：`8db955a^:docs/research/01-trellis-lifecycle.md:249-277` 核对 Trellis `workflow-state-contract.md:251-270`）。
- **Trellis 旧脚本与托管块标记**（约束 `migrate_trellis.py:LEGACY_SCRIPTS`、`_transform_agents`）：旧 Claude hook 脚本为 `session-start.py`、`inject-workflow-state.py`、`inject-subagent-context.py`，根指令文件托管块由 `<!-- TRELLIS:START -->` 至 `<!-- TRELLIS:END -->` 界定（出处：`8db955a^:docs/research/02-trellis-mechanics.md` §2 与 `06-owner-existing.md` §3.2）。
- **上游许可事实**（约束 `AGENTS.md` 硬规则与 `init.py:update_matt`）：Trellis 为 AGPL-3.0（`package.json` 声明 `AGPL-3.0-only`、`COPYRIGHT` 为 `or-later`），`mattpocock/skills` 为 MIT（`vendor/matt/LICENSE`）（出处：`8db955a^:docs/research/07-synthesis.md` §6.1）。
