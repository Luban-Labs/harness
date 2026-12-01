# 核心判断

本表登记被两处以上用来做决定的判断、业务数、限制或保护,每节一张 ≤300 字索引卡,写它是什么和在哪,不写它怎么做;规则见 docs/rules/harness.md「核心判断只写一份」。用 `python3 .claude/hooks/judgments.py` 按需查(`ls`、`show <名>`、`show <名> --detail`、`check`),不整表读进上下文。每节以 `## <概念名>` 开头,下列定义、唯一实现、语义例外、待收口四项(没有写「无」),需要时加「核对」与「详情」。

## Task 目录
- 定义:`.scratch/` 下能当 Task 读的直接子目录:不叫 `archive`、是真目录、`spec.md` 解析得了、名字不含换行;`.scratch` 是符号链接时没有 Task。
- 唯一实现:`.claude/hooks/session_start.py:read_tasks`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`

## Scope
- 定义:spec 头部 `Scope:` 指的项目根内代码目录,只决定「改了代码没补进展」的走查范围;写法不合法时整份 spec 解析失败。
- 唯一实现:`.claude/hooks/session_start.py:task_scope`
- 语义例外:无
- 待收口:`migrate_trellis.py:_normalize_scope` 另写一份(多拦 `.git` 与符号链接,漏拦反斜杠)。
- 核对:`1c5e4ef`

## 认领
- 定义:一个会话认领一个 Task:spec 的 `会话:` 等于该会话 ID 或其 ≥8 位前缀(DSH 顶层须为 `session-` 加 ≥8 位 UUID)。
- 唯一实现:`.claude/hooks/session_start.py:session_matches`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`

## 主工作树
- 定义:放 Task 的那棵工作树:cwd 所在工作树回链到的主树有真 `.scratch/` 时是主树,否则是 cwd 向上首个含 `.scratch/` 的目录。
- 唯一实现:`.claude/hooks/session_start.py:project_roots`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`

## Git 工作树回链
- 定义:一棵 git worktree 与它主树的双向登记:`.git` 文件指向主树 `.git/worktrees/` 下的登记目录,登记与 commondir 又指回来。
- 唯一实现:`.claude/hooks/session_start.py:main_worktree`
- 语义例外:project_roots 还要求主树有真 `.scratch` 才把它当 Task 根;CC 信任根解析直接用回链结果。
- 待收口:无
- 核对:`1c5e4ef`

## hook 已登记
- 定义:配置文件某事件下已有一条与 harness 要装的命令逐字相同的 command。
- 唯一实现:`init.py:missing_hooks`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`

## spec 的节
- 定义:harness 在 spec 里要求的两节:代码围栏外标题以「验收」「进展」开头的二级节;其余正文自由。
- 唯一实现:`.claude/hooks/session_start.py:missing_spec_sections`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`

## 待结案
- 定义:验收里有 `[我]` 项且全部勾上的 Task,只差收件两问、改 done 与归档。
- 唯一实现:`.claude/hooks/session_start.py:ready_to_close`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`

## 项目代码目录
- 定义:不算项目代码的目录:.scratch、.git、.claude、.codex、node_modules、.venv、venv、__pycache__、dist、build、.next、target。
- 唯一实现:`.claude/hooks/stop_evidence.py:excluded_dir`
- 语义例外:同类判断(`judgment_twins.code_file`)另跳过测试目录与测试文件,防测试函数撞名;Stop 兜底仍算测试。
- 待收口:无
- 核对:`03196f9`

## 本会话记录
- 定义:Stop 取证信得过的记录:当前会话主记录及挂在它下面的子代理记录,不含独立进程与并发会话。
- 唯一实现:`.claude/hooks/stop_evidence.py:evidence_sources`
- 语义例外:无
- 待收口:无
- 核对:`03196f9`
- 详情:`docs/judgments/本会话记录.md`

## 本回合
- 定义:当前用户回合:从宿主最后一条有效回合边界(Claude 上轮结束记录、Codex task_started、DSH turn/start)到现在,含中途到达的消息。
- 唯一实现:`.claude/hooks/stop_evidence.py:turn_boundary`
- 语义例外:无
- 待收口:无
- 核对:`03196f9`
- 详情:`docs/judgments/本回合.md`

## CC 项目信任
- 定义:Claude Code 记录里 hasTrustDialogAccepted 严格为 true 的项目;settings 目录、local settings 目录、hook 项目目录与信任键各算各的。
- 唯一实现:`dsh/cc_hooks.py:project_context`
- 语义例外:DSH 未提供 CC 显式 projectConfigRoot 或运行中 worktree 切换参数,不推断这些值。
- 待收口:无
- 核对:`03196f9`

## 本回合编辑
- 定义:本会话及子代理在本回合内成功完成的文件编辑。
- 唯一实现:`.claude/hooks/stop_evidence.py:turn_edits`
- 语义例外:无
- 待收口:无
- 核对:`03196f9`

## 核心判断表条目
- 定义:判断表里的一节:代码围栏外的二级标题概念名、整节原文与「唯一实现」里的 `路径:名`。
- 唯一实现:`.claude/hooks/session_start.py:core_judgment_entries`
- 语义例外:「待定」或旧格式仍保留概念名,没有可机械检查的唯一实现位置。
- 待收口:无
- 核对:`1c5e4ef`

## 工作树代码范围
- 定义:当前 git 仓库登记的全部工作树根目录,较深的根优先认领其中的文件。
- 唯一实现:`.claude/hooks/stop_evidence.py:worktree_roots`
- 语义例外:无
- 待收口:无
- 核对:`03196f9`

## 文档待核
- 定义:核对号无效、或指向的代码现在的内容与核对时不同的判断表卡片,以及点名的代码文件(不含 .md)现在的内容与文档最后修改或核对时不同的文档段落(ADR 不查)。
- 唯一实现:`.claude/hooks/doc_sync.py:document_checks`
- 语义例外:无
- 待收口:无
- 核对:`e12c7ff`

## 判断表形状
- 定义:判断表每节应有的样子:字段齐全、字数在上限内、不写禁写项、唯一实现与核对格式合法、详情文件不断链不成孤儿。
- 唯一实现:`.claude/hooks/judgments.py:table_issues`
- 语义例外:无
- 待收口:无
- 核对:`1c5e4ef`
