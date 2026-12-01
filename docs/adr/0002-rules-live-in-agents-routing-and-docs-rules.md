# 规则放在根 AGENTS.md 路由表与 docs/rules/,不用 .claude/rules/

owner 同时用 Claude 与 Codex,Codex 只读 AGENTS.md(从项目根到当前目录逐级拼接),`.claude/rules/` 的 `paths:` 自动加载只有 Claude 有。所以根 AGENTS.md 只放全项目硬规则和「做什么读哪份」的路由,主题规则放 `docs/rules/` 被路由到才读;代价是路由靠模型读到那一行,是文字约束不是机制。
