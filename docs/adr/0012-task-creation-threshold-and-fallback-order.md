# 建 Task 收紧为三条硬判据且不加建单拦截 hook

2026-10-24 owner 指出「我感觉最近无论大小都在建任务」「你看看建任务的阈值是不是有点低」并拍板「改」(补正 2026-09-12「如果有 bug 需求需要记录,或者我比较确定的小修改需要记录的,也可以建 task」里的「自己已确定」仅指 owner):把建单三条判据放进规则而不加拦截 hook,只等 owner 回一句话或看一眼的事留在对话里、不进看板。

## Considered Options

- 建单时加拦截 hook:放弃,先看文字规则放到建单处是否够用。
- Stop 无认领兜底先过滤已认领 Task 再计数(`.claude/hooks/stop_guard.py:task_reminder`):放弃,老 Task 与已认领 Task 混在一起时会把多 Task 不触发变成单 Task 误提醒,故须先选出候选再按 `foreign` 跳过。
