# Stop 同类判断按名字提醒且不复查,不新增 hook 注册

2026-10-25 owner 定「这明显是编程类」「这个 hook 应该补到 harness 里」「这样的话可以改」:在现有 Stop hook 内以 1.5 秒预算按函数名拆词提醒本轮新写判断的仓库同类,采用每文件先出一个再轮第二个、公开名优先排序,不复查后续改没改也不新增 hook 注册或开关。输出复用 Stop 通道:Claude Code 走 `hookSpecificOutput.additionalContext` 不阻断;Codex 与 DSH 因无该字段走 `{"decision": "block", "reason": ...}`(`.claude/hooks/stop_guard.py:output_message`、`dsh/cc_hooks.py:invoke_hooks`),仍受 `stop_hook_active` 每回合最多一次约束。

## Considered Options

- 强拦或复查后续有没有改:放弃,名字像不等于意思一样,真假判断留给代理、收件与对抗审。
- 按函数体语义比对或追 Bash heredoc 写入:放弃,记录无内容证据且复杂度与时延超预算。
- 只按公开名全局排序:放弃,单个模块的多个 helper 会占满 8 个槽位,掩盖跨模块同名判断。
