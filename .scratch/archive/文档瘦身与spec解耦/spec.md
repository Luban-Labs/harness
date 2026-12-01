Status: done
类型: 功能
建单: 第 1 条(owner 回「1 做 2 lint」「1 换 2 并」)
会话: b33e843d-187e-4b6a-955d-17d6968809da

# 文档瘦身与spec解耦

目标:前半段(采访、spec、切票、ADR、术语)改用 matt 原版 skill,harness 只留 matt 没有的知识库与运行层;spec 只管一个 Task 的进展与完成度,长期知识只在文档里,文档靠触发与 lint 维护,不随 Task 数增长;收口一次各自为政就补一条守卫(出处:owner 本会话「把spec和文档解耦」「1 做 2 lint」「1 换 2 并」「第一个要做这些规范化的应该是本仓库」)。

## 问题

- 文档只涨不缩:四个装了 harness 的项目两个月里规则文档涨 2–14 倍(ticket-seller-tools 14KB→201KB),新增与删除约 3:1;本仓库 `harness.md` 31KB、`decisions.md` 41KB、`docs/research/` 382KB。
- 加文字有触发(收件三问、登记、Stop 点名),删文字没有;规则里的体积上限只写在文字里。
- 文字大量复述代码行为,代码一改就过时:ticket-seller-tools 判断表 97 节有 66 节点名的代码在该节最后一次修改后又改过(按文件粗算)。
- 收件第一问是泛问(逐行过路由表),Agent 答「不受影响」成本最低。
- spec 身兼开工计划、工作日志、长期等待单与知识库,活几周后正文过时。
- interview-me、to-spec、to-tickets 是 9 月从 matt 翻的副本,上游此后已改(ADR 推翻即删、GLOSSARY 改名、to-tickets)。
- 知识库在也防不住各自为政:krapi 的 `is_ban_response` 10-29 已登记,11-23 `preflight.py` 仍另写 `code == 403`;`melonflow/login/store.py` 11-23 带进第二份账号库;都由 owner 11-28 自己发现后收口。Stop 同类点名只认函数名,看不到内联判断和整份抄到兄弟目录。

## 解法

- 前半段只取 matt 的 6 个 skill:grill-with-docs、grilling、domain-modeling、to-spec、to-tickets、setup-matt-pocock-skills,一字不改随 harness 装进项目,替换 interview-me;不装 27 个一起的插件。matt 的 to-spec 用本地 tracker 写 `.scratch/<名>/spec.md`,目录与 harness 一致。
- harness 在 spec 里只管自己的部分:首行 Status、头部键、`## 验收`、`## 进展`;正文由 to-spec 写或自由写。`--new-task <名>` 对已有 spec 补上 harness 部分,没有就生成最小骨架。
- 长期文档四处,各对一个目的(出处:owner「维护文档主要是为了防止各自为政以及进行整体最优治理,以及弥补llm 上下文」):判断表卡片(防各自为政:共用概念是什么 + 指针)、总图(整体最优:块、关系、业务链,每块指向模块文档)、模块文档(补上下文:每模块一张一屏以内的导航卡——负责什么、入口指针、不负责什么交给谁、依赖、代码看不出的坑)、`docs/adr/`(为什么,按 matt 的 ADR 规矩,替换 `docs/decisions.md`)。能机械判的约束写成守卫测试,不写文字;外部平台接口参考属外部事实照留。lint 对模块文档是改写成导航卡,不是删。
- 收件时 hook 精准点名:判断表里指针文件在核对后改过的卡,以及文档里点名了改过文件的地方,逐节答还对 / 已改 / 该删。
- 定期 lint:由 Stop 在收件时按归档数触发,派代理照 harness.md「文档 lint」删过时、复述代码、被推翻的内容,并对照判断表巡检绕开负责处的新写法。

## 不做

- 本 Task 不同步到四个已装项目;做完再定(出处:owner「第一个要做这些规范化的应该是本仓库」)。
- 不再把 harness.md 从项目里拿掉:它与六个 hook 同版本安装,拆开会让规则与 hook 版本脱节(出处:docs/decisions.md 2026-09-10「hook 脚本随项目走」owner 定)。
- 不加字节预算拦截,体积靠 lint 控(出处:owner「2 lint」)。
- 不 fork matt 的 skill 改 `disable-model-invocation`(出处:owner「1 换」时已告知要手敲命令)。
- 不装 matt 全套插件(出处:owner「matt不需要装全套吧」;plugin.json 实测 27 个 skill 一起装,含会自动触发的 handoff、code-review 等与 owner 现有 skill 同名)。
- 不取 matt 的 implement、implement-spec、tdd、code-review:实现与审查照 owner 现有派工规矩(出处:owner 只同意换「前半段」)。
- 不动 `.claude/worktrees/harness-task-worktree-e08131`(出处:git worktree list 实测为别的会话遗留的分离 HEAD 工作树)。

## 影响面

- 整体:落在总图的「采访与 Task」「Stop 检查」「安装与迁移」「开场看板」四块;判断表涉及「Task 目录」「类型」「spec 的节」「工作树代码范围」「代码里某个名字的定义」「判断表形状」「核心判断表条目」。
- 重排:「采访与 Task」块由 matt 插件接管,本仓库只剩 spec 的 harness 部分;「代码里某个名字的定义」随 `dictionary_updates.py` 删除;新增「文档待核」概念(收件提醒与 lint 共用)。总图同步。
- spec 模板 `.agents/skills/interview-me/templates/spec.md`:`session_start.template_skeleton`、`--new-task`、`stop_guard.spec_reminder`、`init.py`、`migrate_trellis.py`、tests(引用)→ 跟改:骨架改为代码内常量,模板文件随 interview-me 删除。
- `类型:` / `--kind`:`session_start.read_task`、`stop_guard.written_specs`(以 `类型:` 认模板 spec)、开场提示文案、tests(引用)→ 跟改:不再生成、不再要求,`--kind` 照收不报错;认模板 spec 改为看 `建单:` 或 `类型:`。
- `dictionary_updates.py`:`stop_guard.dictionary_reminder`、`init.HOOKS`、`migrate_trellis` 复制清单、`tests/test_dictionary_updates.py`、`tests/test_dsh_bridge.py`、`tests/test_init.py`、`tests/test_migrate_trellis.py`、`tests/test_core_judgments.py`、判断表两节(引用)→ 跟改为 `doc_sync.py`。
- `docs/decisions.md`:`init.py` 新装时生成、harness.md 与 interview-me 引用、本仓库内容(引用)→ 跟改:改用 `docs/adr/`,init 不再生成,本仓库内容按 ADR 门槛迁移后删。
- harness.md 节名「设计从整体到局部」「改动的影响面」「核心判断只写一份」:各项目路由表、`templates/AGENTS.md`、tests 断言(引用)→ 不受影响:节名保留。
- 已装四个项目的副本(副本)→ 已知差异:本 Task 不同步,记在「不做」。
- owner 记忆 `harness-project-lifecycle`(人照着读)→ 跟改:研究报告删除后更新指向。
- 复用:判断表解析 → 复用 `judgments.py` 现有解析与 `table_issues`;编辑取证与工作树范围 → 复用 `stop_evidence`;孤儿详情 → 复用 `judgments.orphan_details`。

## 实现决策

- spec 的 harness 部分:首行 `Status:`;头部键 `建单:`、`会话:`、`Scope:`、`工作区:`、`Tickets:`;`## 验收`(`[我]`/`[你]`/`[等]` 勾选框)与 `## 进展` 必有;其余节自由,不再查「骨架以外的节」;有「不做」节时照旧查出处。骨架写成 `session_start.py` 内常量。
- `--new-task <名>`:`.scratch/<名>/spec.md` 已存在(matt to-spec 写的)就只补缺的头部键与两节,不动正文;不存在就写最小骨架(Status、建单、目标一行、验收、进展)。`--kind` 可省、照收、不写进文件。
- matt 的 6 个 skill 放在本仓库 `vendor/matt/<skill>/`,原样拷自 mattpocock/skills,提交号记在 `vendor/matt/SOURCE`(当前 `fe3b143`);`init.py` 与升级把它们拷进项目 `.agents/skills/<skill>/`,`.claude/skills/<skill>` 符号链接指过去(沿用 interview-me 的装法);`init.py --update-matt` 从 GitHub 拉最新覆盖 `vendor/matt/` 并改 SOURCE。装完提示在项目里手敲一次 `/setup-matt-pocock-skills` 选本地 markdown。
- 判断表卡片加可选字段 `- 核对:` `<提交号>`,表示这张卡在该提交时核对为真;缺省按该节最后一次修改的提交算。卡片「待核」= 核对提交之后有提交改过它「唯一实现」点名的文件。
- 普通文档可写一行 `<!-- 核对: <提交号> -->` 答「还对」,与卡片 `核对:` 同一口径;核对号无效时标「核对无效」并算待核。
- `doc_sync.py` 取代 `dictionary_updates.py`:①判断表待核卡;②其余文档(`docs/**/*.md` 除判断表与 ADR、根 AGENTS.md)里反引号点名的仓库文件在该文档最后一次修改后又改过;③lint 预检 CLI(`python3 .claude/hooks/doc_sync.py lint`):①②全量、找不到的路径、孤儿详情、兄弟目录同名且相似的模块、各文档字节;④lint 触发:上次 `docs(lint):` 提交以来新归档的 Task ≥5(从没 lint 过按全部归档数)。
- Stop 在「[我] 全勾、该收件」那条提醒后附 ①② 前 3 条与总数,及 ④ 命中时的 lint 提示;算不出或超时只跳过这一段。
- 收件两问:①逐条答 Stop 点名的文档节「还对(卡片把核对改成当前提交号)/ 已改 / 该删」;②本 Task 有过 ADR 三条门槛的决定就写进 `docs/adr/`,推翻旧 ADR 就删旧的;本 Task 收口了一个各自为政就补一条守卫测试。删掉「是否有需沉淀的规则」与「正文和最终状态一致吗」。
- 「文档 lint」:执行者是收件时被提示的会话,派一个只做这件事的代理;先跑预检,再做语义判断:删复述代码行为的、过时的、被推翻的;卡片定义改成「是什么」;对照判断表巡检上次 lint 以来的提交,找绕开已登记负责处的新写法,能修就修、修不了登记待收口;提交信息以 `docs(lint):` 开头。
- 判断表卡片的「待收口」只记同一判断还有几份没收成一份,不记未验证事项。
- 派工:T1 代码与测试派 Codex(额度→Codex);T2 规则文字派 Claude 子代理;T3 本仓库 lint 首跑在 T1、T2 合入后做;终审派 Agy 交叉审。

## 测试决策

- 切入点沿用现有:`--new-task` 与 Stop 走子进程整链(先例 `tests/test_spec_template.py`、`tests/test_stop_proactive.py`);`doc_sync` 用临时 git 仓造提交(先例 `tests/test_judgments.py`、`tests/test_dictionary_updates.py`)。
- 必测:已有 matt 正文的 spec 被 `--new-task` 补齐且正文不变;只有验收与进展的 spec 不报缺节;改了卡片点名的文件后收件提醒列出该卡,核对改成新提交号后不再列出;归档数达阈值时出 lint 提示;任一 doc_sync 异常时 Stop 其余提醒照常。

## 未知

- 已解决:Codex 从项目 `.agents/skills/` 发现 6 个 skill,grilling 与 domain-modeling 自动可用,其余 4 个按 `allow_implicit_invocation: false` 只能手敲 `$to-spec` 等调用(12-01 临时项目实测)。

## 验收

- [x] [我] 全量测试通过:`python3 -m unittest discover -s tests -v`。
- [x] [我] 在临时项目演示:matt 格式的 spec 经 `--new-task` 补齐后 Stop 不报格式问题;造一次改动让收件提醒点名判断表卡片,改核对后消失;归档 5 个 Task 后出 lint 提示。
- [x] [我] 本仓库按新规矩跑完首轮 lint:`harness.md` ≤15KB 且不复述 hook 判定;`docs/decisions.md` 迁成 `docs/adr/` 后删除;判断表定义改成「是什么」并标核对;`docs/research/` 删除;interview-me 删除。
- [x] [我] 本仓库装上 matt 的 6 个 skill 并按本地 tracker 配好,Claude 与 Codex 都能发现;按 to-spec 写出的 spec 经 `--new-task` 补齐后能被看板与 Stop 认出。
- [x] [我] Agy 交叉对抗审一轮,blocking 与 important 修完自验。
- [x] [你] 回「合」,我把分支合进 main(本仓库没有持续授权)。

## 进展
- 12-01 18:00 done: 建 Task,定方案 | next: 我: 开 worktree,派 T1 给 Agy、T2 给 Claude 子代理
- 12-01 18:40 done: 开 worktree doc-slim 与 doc-slim-rules,vendor/matt 放好 6 个 skill(fe3b143);T1 派 Agy(hca t1pt),T2 派 Claude 子代理 | next: 等: T1、T2 回包(回看: 回包自动唤醒本会话)
- 12-01 18:50 done: owner 问为何不用 Codex;Agy 未改文件即停(hca t1pt),T1 改派 Codex(hca t1pv),终审改由 Agy | next: 等: T1、T2 回包(回看: 回包自动唤醒本会话)
- 12-01 19:05 done: owner 说明文档三个目的,长期文档改为四处(加模块导航卡),已转告 T2 | next: 等: T1(hca t1pv)、T2 回包(回看: 回包自动唤醒本会话)
- 12-01 20:10 done: T1(Codex)与 T2 合入 doc-slim,本仓库装上 6 个 matt skill,修 doc_sync 裸文件名误报,285+1 测试过 | next: 等: T3 首轮 lint 子代理回包(回看: 回包自动唤醒本会话),之后派 Agy 交叉审
- 12-01 20:45 done: T3 首轮 lint 合入(8db955a),修 doc_sync 文档互引漂移与符号链接(06f4d03),287 测试过;临时项目端到端演示通过;Codex 实测能发现 skill(手敲用 $名) | next: 等: Agy 交叉终审(hca t1q3,回看: 回包自动唤醒本会话)
- 12-01 21:40 done: Agy 终审 1 blocking 6 important 全修(1c5e4ef),295 测试过;收件答 11 张待核卡(739257c);补文档级核对标记派 Codex(hca t1qf) | next: 等: Codex 回包(回看: 回包自动唤醒本会话),之后请 owner 回「合」
- 12-01 22:00 done: 文档级核对标记(5817250),299 测试过,本仓库 lint 待核与漂移清零(b0b5d8e) | next: 你: 回「合」,我把 doc-slim 合进 main
- 12-01 22:10 done: 收件:影响面跟改项已做(含记忆),正文补文档核对一条,ADR 0009 已记本 Task 决定;归档 | next: 你: 回「合」,我把 doc-slim 合进 main 并推送
- 12-01 22:20 done: owner 回「合」,doc-slim 合进 main(11aa220),删两个 worktree | next: 你: 回「推」才推送(origin 是公开仓)
