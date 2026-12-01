# Stop 只凭本会话自己的记录判定「改过代码」

判定本会话改没改代码,只认 mtime 晚于 spec 的候选文件里、Stop 输入的会话记录及其子代理记录中有成功编辑或命令点名的那些。并发会话的写入会落进别的会话的时间窗,formatter 也会挪动 mtime,只看 mtime 或共享时间标记都无法归因。

## Considered Options

- SessionStart 落 `.scratch/.session` 时间标记、Stop 比 mtime:放弃,两个会话同开一个项目会互相覆盖、互相误报。
