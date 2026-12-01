# hook 脚本与 harness.md 随项目复制,不按绝对路径引用 harness 仓库

owner 定:hook 放项目 `.claude/hooks/`(`.codex/hooks` 链过去),`docs/rules/harness.md` 与这些脚本同版本一起复制,项目不依赖 harness 仓库的位置,换机器、云端会话也能跑。代价是升级要重新复制,各项目的副本可能停在旧版本。

## Considered Options

- 项目路由表直接指向 harness 仓库里的 harness.md、不复制:放弃,规则会与项目里复制的 hook 版本脱节。
