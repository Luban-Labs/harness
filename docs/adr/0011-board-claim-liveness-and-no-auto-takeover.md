# 看板按进程登记与 10 小时阈值标活,不做跨会话拦截与自动抢单

2026-10-24 owner 确认「可以 就这样」:SessionStart 看板结合 CC 进程登记(`~/.claude/sessions/<pid>.json`)与 10 小时静默阈值,每窗口仅注入一次「在做 / 挂着 / 断了」结论;断了的 Task 按条件与五步接手,进行中 Task 的交接写进 spec 而不写全仓单份的 `HANDOFF.md`(多 Task 并行会互盖)。

## Considered Options

- Stop 每轮查「改了别人认领的 spec」:放弃,owner 说 `[你]` 项已做时本就该跨会话勾选,且旧编辑会反复误报。
- hook 写心跳文件:放弃,hook 保持只读。
- 新会话主动抢「断了」的 Task:放弃,仍须 owner 点名、说「继续」且唯一断开或待结案搁置超 1 小时才接。
