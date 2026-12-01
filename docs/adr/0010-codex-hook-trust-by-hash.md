# Codex hook 信任按定义哈希打印条目,不写用户配置也不绕过信任

2026-09-10 owner 拍板「信任」:`init.py` 与 `migrate_trellis.py` 复现 Codex `hook_hash` 算法并打印 `[hooks.state]` 信任条目由用户追加到 `~/.codex/config.toml`,不替用户改全局配置,也不把 `--dangerously-bypass-hook-trust` 写进持久配置。代价是 Codex 改哈希算法时打印条目会失效,由 `tests/test_init.py` 对照向量先报警。

## Considered Options

- 把 `--dangerously-bypass-hook-trust` 写进持久配置绕过信任:放弃,该参数仅限验证时临时使用。
- 脚本直接写入 `~/.codex/config.toml`:放弃,用户级配置由 owner 落盘。
