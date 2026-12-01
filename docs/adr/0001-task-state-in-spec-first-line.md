# Task 状态只存在 spec 首行

一个 Task 就是 `.scratch/<名>/` 目录,`spec.md` 首行 `Status:` 是它唯一的状态,不另建 tasks.json 之类的索引;看板与 Stop 每次现读磁盘。两份真相要同步,漏改一处就对不上。

## Considered Options

- 再维护一份 tasks.json 索引:放弃,原因同上。
