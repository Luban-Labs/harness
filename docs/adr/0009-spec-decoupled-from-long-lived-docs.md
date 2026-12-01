# spec 与长期文档解耦,前半段用 matt 原版 skill

spec 只管一个 Task 的进展与完成度,寿命到归档为止;长期知识只放判断表卡片、总图、模块导航卡与 ADR 四处,能机械判的写守卫测试,靠收件时 hook 点名待核文档和定期文档 lint 维护。采访、spec、切票改用原样拷入的 mattpocock/skills 六个 skill,harness 只管 spec 的首行、头部、验收与进展。规则文档两个月涨了数倍且大量复述代码而过时,翻译来的 skill 副本也落后上游。

## Considered Options

- interview-me 八节模板、必填节由 Stop 检查、收件三问:放弃,spec 兼当知识库,活几周后正文过时。
- 翻译并改写 matt 的 to-spec、to-tickets:放弃,副本要自己跟上游。
- 装 matt 全套插件:放弃,27 个 skill 一起装,含与 owner 现有 skill 同名的自动触发项。
- 限制 spec 正文在一页以内:放弃,2026-10-24 owner 定「有的地方不能省,也不应该必须一页内」,其余正文自由不设篇幅上限。
