# 没有活可干时 harness 注入零字节

没有进行中、待开工、等你的事和等事件的 Task 时,SessionStart 什么都不注入;每个上下文进入点都要写明触发条件与上限,写不出的不加。owner 最怕无关时被塞一堆无关上下文;2026-10-08 owner 定「harness 缺口补一下」「放宽」,待开工 Task 只注入一行名字,换来 agent 能把口语对上已有 spec。

## Considered Options

- 只在有 in-progress 时注入:放弃,会话清空后 agent 不知道已有 ready-for-agent 的 Task,锚定旧代码答偏过。
