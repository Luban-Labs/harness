# 总图

<!-- 核对: 43e4d2e -->

在一页内画项目的块、块之间的关系与业务链,每块一句职责,并链接它的模块文档与 `docs/rules/core-judgments.md` 概念;不写模块内部、字段与流程步骤。设计时先读,块或关系变了才改。

业务链:

```text
需求 ──/grill-with-docs、/to-spec──→ spec 正文 ──--new-task──→ Task(验收、进展)
                                                                 │ 认领
                                                                 ↓
DSH 事件 ──→ DSH 桥接 ──────────────────────────────────→ 开场看板 / Stop 检查
                                                                 │ [我] 全勾
代码改动 ──提交──→ 文档维护 ──待核卡、点名改过文件的文档──→ 收件两问 ──→ 归档
                    │ 归档够数
                    └──lint 预检──→ 长期文档(判断表、总图、ADR)

安装与迁移 ──hook、harness.md、matt skill──→ 项目
```

职责表:

| 块 | 职责 | 模块文档 | 职责表概念 |
| --- | --- | --- | --- |
| 前半段 skill | 采访、写 spec、切票、术语与 ADR,原样来自 mattpocock/skills | 无,入口 `.agents/skills/to-spec/SKILL.md` | 无 |
| Task 与看板 | 读 Task、补齐 spec 的 harness 部分、生成开场看板与 `--board --json`(version 1 供外部 `task-board` pane mod 消费,改名或删字段须升版本) | 无,入口 `.claude/hooks/session_start.py:main` | 「Task 目录」「Scope」「认领」「主工作树」「Git 工作树回链」「spec 的节」「待结案」 |
| Stop 检查 | 按本会话证据提醒结案、接着做、补进展、spec 格式与同类判断 | 无,入口 `.claude/hooks/stop_guard.py:main` | 「本会话记录」「本回合」「本回合编辑」「项目代码目录」「工作树代码范围」「DSH 宿主识别」「代码工作树根」 |
| 文档维护 | 收件时点名待核文档,lint 预检与触发,判断表按需查与形状检查 | 无,入口 `.claude/hooks/doc_sync.py:main`、`.claude/hooks/judgments.py:cli` | 「文档待核」「核心判断表条目」「判断表形状」「项目内安全路径」 |
| 安装与迁移 | 把 hook、规则、模板与 matt skill 装进项目,迁移 Trellis 项目 | 无,入口 `init.py:main`、`migrate_trellis.py:main` | 「hook 已登记」「路由表定位」 |
| DSH 桥接 | 按 DSH 宿主事件运行受信任的 CC hook | `dsh/research_evidence.md`(外部协议证据),入口 `dsh/cc_hooks.py:main` | 「CC 项目信任」 |
