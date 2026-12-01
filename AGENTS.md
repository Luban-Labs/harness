## 全项目硬规则

- 使用 python3 ≥3.9 标准库，保持零第三方依赖。
- hook 脚本遇到任何异常都放行，不输出，退出码为 0。
- Codex 的 `--dangerously-bypass-hook-trust` 仅限验证时临时使用，不得写进持久配置。
- 不得复制 Trellis(AGPL-3.0) 代码或模板文件；`vendor/matt/`(MIT) 须保留上游 `LICENSE` 与 `SOURCE`。
- 对外提交、公开推送、强推、删数据或远端分支、改写历史及付款凭据须 owner 逐件本会话原话；转达已推上主干的授权条目须附提交号，核对原文后照办。

## 路由表

| 做什么 / 改到哪 | 读 |
| --- | --- |
| 开始做或收一个 Task | docs/rules/harness.md |
| 设计前梳理整体 | docs/rules/architecture.md |
| 改动会改变已有的值、字段含义、规则、接口或判断(没建 Task 也算) | docs/rules/harness.md「改动的影响面」 |
| 新写或改一个判断、业务数、限制或保护 | docs/rules/core-judgments.md |
| 写或改长期文档(判断表、总图、模块文档、ADR) | docs/rules/harness.md「长期文档」 |
| 改 hook 脚本 | 先读 tests/，先跑 `python3 -m unittest discover -s tests -v` |
| 给一个项目装 harness | `python3 init.py --help` |
| 把一个 Trellis 项目迁到 harness | `python3 migrate_trellis.py --help` |
| 改 DSH 调度器或核对 Claude Code hook 协议 | dsh/research_evidence.md |
| 核对 Claude Code、Codex 宿主协议与 Trellis 迁移输入契约 | docs/references/host-platforms.md |

## Agent skills

### Issue tracker

Issues and specs live as local markdown under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: one root `GLOSSARY.md` plus `docs/adr/`. See `docs/agents/domain.md`.
