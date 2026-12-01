# 核心判断

本表登记被两处以上用来做决定的判断、业务数、限制或保护,每节一张 ≤300 字索引卡,写它是什么和在哪,不写它怎么做;规则见 docs/rules/harness.md「核心判断只写一份」。用 `python3 .claude/hooks/judgments.py` 按需查(`ls`、`show <名>`、`show <名> --detail`、`check`),不整表读进上下文。每节以 `## <概念名>` 开头,下列定义、唯一实现、语义例外、待收口四项(没有写「无」),需要时加「核对」与「详情」。

## Task 目录
- 定义:`.scratch/` 下能当 Task 读的直接子目录:不叫 `archive`、是真目录、`spec.md` 解析得了、名字不含换行;`.scratch` 是符号链接时没有 Task。
- 唯一实现:`.claude/hooks/session_start.py:read_tasks`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## Scope
- 定义:spec 头部 `Scope:` 指的项目根内代码目录,只决定「改了代码没补进展」的走查范围;写法不合法时整份 spec 解析失败。
- 唯一实现:`.claude/hooks/session_start.py:task_scope`
- 语义例外:无
- 待收口:`migrate_trellis.py:_normalize_scope` 另写一份(多拦 `.git` 与符号链接,漏拦反斜杠)。
- 核对:`43e4d2e`

## 认领
- 定义:一个会话认领一个 Task:spec 的 `会话:` 等于该会话 ID 或其 ≥8 位前缀(DSH 顶层须为 `session-` 加 ≥8 位 UUID)。
- 唯一实现:`.claude/hooks/session_start.py:session_matches`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## 主工作树
- 定义:放 Task 的那棵工作树:cwd 所在工作树回链到的主树有真 `.scratch/` 时是主树,否则是 cwd 向上首个含 `.scratch/` 的目录。
- 唯一实现:`.claude/hooks/session_start.py:project_roots`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## Git 工作树回链
- 定义:一棵 git worktree 与它主树的双向登记:`.git` 文件指向主树 `.git/worktrees/` 下的登记目录,登记与 commondir 又指回来。
- 唯一实现:`.claude/hooks/session_start.py:main_worktree`
- 语义例外:project_roots 还要求主树有真 `.scratch` 才把它当 Task 根;CC 信任根解析直接用回链结果。
- 待收口:无
- 核对:`43e4d2e`

## hook 已登记
- 定义:配置文件某事件下已有一条与 harness 要装的命令逐字相同的 command。
- 唯一实现:`init.py:missing_hooks`
- 语义例外:无
- 待收口:Claude/Codex 配置路径与命令前缀对在 `init.py:build_plan` 与 `migrate_trellis.py:_plan_configs`、`_fully_migrated` 各写一份。
- 核对:`43e4d2e`

## spec 的节
- 定义:harness 在 spec 里要求的两节:代码围栏外标题以「验收」「进展」开头的二级节;其余正文自由。
- 唯一实现:`.claude/hooks/session_start.py:missing_spec_sections`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## 待结案
- 定义:验收里有 `[我]` 项且全部勾上的 Task,只差收件两问、改 done 与归档。
- 唯一实现:`.claude/hooks/session_start.py:ready_to_close`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## 项目代码目录
- 定义:不算项目代码的目录:.scratch、.git、.claude、.codex、node_modules、.venv、venv、__pycache__、dist、build、.next、target。
- 唯一实现:`.claude/hooks/stop_evidence.py:excluded_dir`
- 语义例外:同类判断(`judgment_twins.code_file`)与兄弟相似模块(`doc_sync.similar_modules`)另跳过测试目录与测试文件;Stop 兜底仍算测试。
- 待收口:无
- 核对:`43e4d2e`

## 本会话记录
- 定义:Stop 取证信得过的记录:当前会话主记录及挂在它下面的子代理记录,不含独立进程与并发会话。
- 唯一实现:`.claude/hooks/stop_evidence.py:evidence_sources`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`
- 详情:`docs/judgments/本会话记录.md`

## 本回合
- 定义:当前用户回合:从宿主最后一条有效回合边界(Claude 上轮结束记录、Codex task_started、DSH turn/start)到现在,含中途到达的消息。
- 唯一实现:`.claude/hooks/stop_evidence.py:turn_boundary`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`
- 详情:`docs/judgments/本回合.md`

## CC 项目信任
- 定义:Claude Code 记录里 hasTrustDialogAccepted 严格为 true 的项目;settings 目录、local settings 目录、hook 项目目录与信任键各算各的。
- 唯一实现:`dsh/cc_hooks.py:project_context`
- 语义例外:DSH 未提供 CC 显式 projectConfigRoot 或运行中 worktree 切换参数,不推断这些值。
- 待收口:无
- 核对:`43e4d2e`

## 本回合编辑
- 定义:本会话及子代理在本回合内成功完成的文件编辑。
- 唯一实现:`.claude/hooks/stop_evidence.py:turn_edits`
- 语义例外:无
- 待收口:`stop_evidence` 的 `edited_paths`(漏 `move_path`)、`edit_pieces`(漏 `NotebookEdit`)与 `judgments:edited_table_worktree` 各提路径。
- 核对:`43e4d2e`

## 核心判断表条目
- 定义:判断表里的一节:代码围栏外的二级标题概念名、整节原文与「唯一实现」里的 `路径:名`。
- 唯一实现:`.claude/hooks/session_start.py:core_judgment_entries`
- 语义例外:「待定」或旧格式仍保留概念名,没有可机械检查的唯一实现位置。
- 待收口:无
- 核对:`43e4d2e`

## 工作树代码范围
- 定义:当前 git 仓库登记的全部工作树根目录,较深的根优先认领其中的文件。
- 唯一实现:`.claude/hooks/stop_evidence.py:worktree_roots`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## 文档待核
- 定义:核对号无效、或指向的代码在 `HEAD` 与核对时内容不同的判断表卡片,以及点名的代码文件(不含 .md)在 `HEAD` 与文档最后修改或核对时内容不同的文档段落(ADR 不查)。
- 唯一实现:`.claude/hooks/doc_sync.py:document_checks`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## 判断表形状
- 定义:判断表每节应有的样子:字段齐全、字数在上限内、不写禁写项、唯一实现与核对格式合法、详情文件不断链不成孤儿。
- 唯一实现:`.claude/hooks/judgments.py:table_issues`
- 语义例外:无
- 待收口:无
- 核对:`43e4d2e`

## DSH 宿主识别
- 定义:当前 hook 进程由 DSH 调度器拉起(`HARNESS_HOST=dsh`)。
- 唯一实现:`.claude/hooks/stop_evidence.py:dsh_host`
- 语义例外:无
- 待收口:`.claude/hooks/session_start.py:main` 两处内联判 `HARNESS_HOST == "dsh"` 绕开 `dsh_host`。
- 核对:`43e4d2e`

## 代码工作树根
- 定义:包含给定目录的 git 代码工作树顶层目录。
- 唯一实现:`.claude/hooks/stop_evidence.py:git_root`
- 语义例外:`dsh/cc_hooks.py:git_roots` 直接读 `.git` 不起子进程,并同时返回主树。
- 待收口:`.claude/hooks/judgment_twins.py:reminder` 内联跑 `git rev-parse --show-toplevel` 绕开 `git_root`。
- 核对:`43e4d2e`

## 项目内安全路径
- 定义:项目根内、各段无软链的普通文件。
- 唯一实现:`.claude/hooks/judgments.py:inspect_project_file`
- 语义例外:`migrate_trellis.py` 另拦 `.git` 且验链接允许叶软链。
- 待收口:
  - `migrate_trellis` 的 `_safe_without_follow`/`_safe_parents` 另写两份
  - `doc_sync:missing_file`、`session_start:core_judgments` 仍跟软链
- 核对:`43e4d2e`

## 路由表定位
- 定义:按单行标题 `#{1,6} 路由表` 识别的路由表段(模板提取固定行,迁移补齐缺失行)。
- 唯一实现:`init.py:fixed_routing_table`
- 语义例外:无
- 待收口:
  - `migrate_trellis.py:_missing_routes` 另写一份单行正则
  - `_transform_agents`、`_fully_migrated` 用整篇 `re.M` 正则(`\s+` 跨行)与逐行定位分叉
- 核对:`43e4d2e`
