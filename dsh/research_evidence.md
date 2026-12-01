# CC/DSH 本机 hook 事实核对（只读调查）

核对时点：2026-10-25 19:50 Australia/Sydney。只读文件与已安装程序；没有启动或重启 CC/DSH，没有执行 hook。以下源码结论只绑定当前安装版本，未把源码推断写成真实会话已触发。

## 证据来源

- CC 可执行文件：`/Users/sangba/.local/share/claude/versions/2.1.310`，Mach-O arm64，内嵌 `// Version: 2.1.310` JS；SHA-256 `ffb64331bc0ee1b69efb7c2c428bd3ab516bc31b75bf60886b356c97c1c25ffd`。下文数字是该文件的**字节偏移**，供 `mmap.find` 复查。符号是压缩后的本机名，跨版本不稳定。
- DSH Claude 桥接：`/Users/sangba/.dsh/profiles/desktop/node_modules/@deepseek-ai/dsh-hooks-claude-code/lib/index.js`；SHA-256 `c4f3f5d92c82e790593d977d95eef0afa4ffad07bb9b9d1609ae613fe6a76283`。

## 三种独立的目录/信任值

| 用途 | CC 2.1.310 源码路径 | 普通本地启动结论 |
| --- | --- | --- |
| 项目 `settings.json` | `H()` (217165838) 传 `cwd:ci(), projectConfigDir:no()??undefined`；`FEn` (216695323) 的 `projectSettings` 为 `projectConfigDir??cwd`；`mK/gT` (216698001) 接 `.claude/settings.json` | 无显式 projectConfigRoot 时读**启动 cwd** 下的文件；不是自动按 git root 读。 |
| 项目 `settings.local.json` | 同一 `FEn` 的 `localSettings` 为 `S1(cwd,canonicalGitRoot)`；`S1/s9r/_Ei` (216695569) 核验主根、当前 uid 与 `.git`、`.claude` 所有者；`vpe` (216698425) 还可能合并 cwd 中的 legacy local 文件 | 安全核验通过时可读 canonical git root 的 local 文件；失败时留在 cwd。还需考虑 legacy cwd 文件。 |
| hook `CLAUDE_PROJECT_DIR` | session 初始化 `Er(e=bis())` (215670...) 存 `{originalCwd:e,projectRoot:e,cwd:e}`；`ao()` (215675058) 读 session `projectRoot`；执行 command hook 的 `Vn=fn??b.projectRoot` (228789...)，`fn=no()` 即 `launchOptions.projectConfigRoot()` (215686833)；环境 `CLAUDE_PROJECT_DIR:Yt(Vn)` (228792543) | 通常是会话**启动目录**；显式 projectConfigRoot 优先。进入 worktree 或某些目录切换会调用 `jxe(pe())` (例如 255222605、257875153) 改 session projectRoot。它不等于信任键，也未必等于执行时 `cwd`。 |
| 持久信任键 | `WP` (218774...) 先查 `aKe()`；`aKe` (218806714) 用 `wM(cwd)`；`wM -> oi -> hr(.git root) -> Et` (217009431–217011424)；`Et/Qn` 核实 worktree `.git` 的 `gitdir/commondir/gitdir` 回链，归到主工作树；`iKe` (218771100) 严格 `projects[e].hasTrustDialogAccepted===true` | 优先候选是 canonical git root，可靠 worktree 归到主树。`WP` 接着走 `Q_(config,cwd)`：`Z_` 从 cwd 逐级找接受信任的键，到当前 worktree git root 为止；非 git 则可能上溯到文件系统根。因此**不是只查主树一个键**。 |

注意：上述 session `projectRoot` 是 CC 生命周期值。DSH 日志只给初始 `header.cwd`、后续桥接给当前工作目录，不能无证据复原 CC 的显式 projectConfigRoot、worktree 切换或当前 permission mode。

## matcher、hook 输出与插件

- CC `Mst` (228804894) 对 Pre/PostToolUse/Failure/PermissionRequest/Denied 取 `tool_name`，SessionStart 取 `source`，SubagentStart/Stop 取 `agent_type`；Stop 无 matcher subject。`Hte/aMn` (228804523、228807386)：无 matcher 或 `*` 全选；简单字符集模式按 `|` 拆字面候选，工具类也可含逗号/空格，大小写敏感；还可匹配工具别名/家族；其他模式走 regex 测试。故 CC 配置 `Edit|Write|MultiEdit` 不会仅因 DSH 的 `edit/write` 而命中。DSH 桥接自身 `selectHookGroups(..., exec.name, 'claude-code')` (index.js:170, 253)，需另按其协议核对，不能把 CC 的匹配规则直接当桥接规则。
- CC 的 PreToolUse 输出在 `hookSpecificOutput.permissionDecision` (228781241 起) 接受 `allow/deny/ask/defer`，也读取 `additionalContext/updatedInput`；顶层 `decision` 仅为旧 `approve/block` (228739735)。CC 命令退出 2 阻断，非零且非 2 是普通错误（228883591、228883928；具体事件映射还需按事件复核）。DSH 桥接 `index.js:253–266` 把合并后的 `deny/ask` 映成工具拒绝/询问；它当前 payload 未含 `permission_mode`。外部 `public-push-guard.sh` 依赖该字段与 `CLAUDE_PROJECT_DIR`，不可猜一个 CC permission mode 填入。
- CC 插件开关 `A8` (223256799) 按 managed → user → project → local → flag 的 `enabledPlugins` 层顺次覆盖，true 加入、false 删除。安装记录筛选 `EO/One` (229666...)：`user/managed` 接受；`project/local` 要 `projectPath===originalCwd` 或双方 `wM()` canonical git root 相等；macOS 只用此筛选。`D5n` (229824379) 多条候选时取首个安全且现存的 `installPath`，否则首个候选。插件 loader 在 229868... 自动读 `hooks/hooks.json`，manifest `hooks` 另可为字符串、列表或对象；重复路径去重；`h5n` (229873672) 对同事件的 hook 组按原顺序拼接。
- CC 运行时 hook 收集 `B2/c` (223251444) 从多种注册源拼成事件数组，`BL` (228826...) 再接 session/function hooks；项目 settings、插件文件和临时注册钩子不能用对象键覆盖来模拟。用户指定的调度范围仅含用户、已信任项目和启用插件的 command hooks；其它 CC 注册源不在本次枚举中。
- DSH 桥接只解析 `SessionStart/UserPromptSubmit/PreToolUse/PostToolUse/Stop/SubagentStart/SubagentStop`，只运行 command hooks（index.js:7–100）；启动时读一次单一 `configPath` (index.js:139–151)，不自动合并项目 `.claude/settings.json`。每个工具事件用 `exec.name` 作 matcher subject，stdin `tool_name=exec.name, tool_input=exec.arguments, tool_use_id=exec.callId` (index.js:253–284, 376–390)；`transcript_path:""`，Stop `stop_hook_active:false` (index.js:357–398)。工具名实际小写：`bash/read/write/edit/glob/grep`，相应参数为 `command`；`file_path,offset?,limit?`；`file_path,content`；`file_path,old_string,new_string,replace_all?`；`pattern,path?`；`pattern,path?,include?`（已装 DSH app 的 `dsh-tool-bash-persistent`, `dsh-tool-fs`, `dsh-tool-fs-search` 源码）。
- 上一条的 `bash` 参数简写仅列公共 `command` 字段；**当前 desktop/base 挂载的是 `dsh-tool-bash`，不是 `dsh-tool-bash-persistent`**。当前 `bash` 完整基础输入是 `{description:必填, command:必填, timeoutMs?, workdir?, run_in_background?}`，权限字段随部署配置；依据已装 app 的 `dsh-base/cordis.patch.yml:281–283` 与 `dsh-tool-bash/lib/index.js:493–525`。
- CC 同事件并发：`LD` (228876889) 对匹配到的 `xe` 用 `xe.map(async handler)` 启动各 handler，(228884444) 用 `Promise.all` 汇合；普通 settings/plugin 的相同 command 仍按条目运行，没有命令级去重。Stop 输入在 (228756551) 一次构造 `stop_hook_active:s`，该次全部 handler 收同一个 payload；block 后只在后续 Stop 迭代的 guard (234453859) 把 flag 变 true。DSH 桥接原实现的双层 `for` 是串行 (index.js:172–213)，两者存在执行顺序差异。
- CC **command hook** 占位符分两路：shell form（无 `args`）在 AU (228791707–228794...) 用原 `e.command` 作为 shell 字符串，仅把 `CLAUDE_PLUGIN_ROOT`、`CLAUDE_PROJECT_DIR` 放入进程 env，**不**预先替换命令文本；POSIX shell 单引号内的 `${CLAUDE_PLUGIN_ROOT}` 因此保留字面，双引号或裸写由 shell 展开。exec form（有 `args`）对 command 与每个 args 元素先 `replaceAll("${CLAUDE_PROJECT_DIR}",projectDir)`，有插件根时再 `replaceAll("${CLAUDE_PLUGIN_ROOT}",pluginRoot)`，以及插件数据目录；随后无 shell 直接 spawn。此处的替换与其它插件配置/skill/MCP 使用的 `Tde` 函数不同，不能把 `Tde` 的做法套到 shell hook。
- DSH 桥接其余事件与字段限制：SessionStart 仅提供 `startup`/`resume` source；SubagentStart/SubagentStop 固定 `agent_type=general-purpose`；不提供 `CLAUDE_ENV_FILE`，Stop 载荷无 `last_assistant_message`（依据同上桥接 `lib/index.js`，2026-10-25 核对）。

## 当前 DSH 工具名与输入字段

依据已装 app 的 `dsh-base/cordis.patch.yml`、desktop profile patch 与各 `dsh-tool-*/lib`；preset 可能过滤工具，动态 MCP/扩展可增工具。语义近似只帮助定位原 CC hook；不能把不等价参数改名后假装原 hook 已执行。

| DSH 实际注册名 | 关键 `tool_input` 字段 | CC 对应判断 |
| --- | --- | --- |
| `bash` | `description`, `command` 必填；`timeoutMs?`, `workdir?`, `run_in_background?` | 对应 CC `Bash`。CC 本机 Bash 输入 `timeout` 是毫秒（binary 230123567），DSH `timeoutMs` 可原值映射；与 hook 配置的秒单位 timeout 分开。 |
| `read`, `write`, `edit` | `file_path,offset?,limit?`；`file_path,content`；`file_path,old_string,new_string,replace_all?` | 对应 CC `Read/Write/Edit`；本机外部文件 hook 所需 `file_path/content/new_string` 可直读。 |
| `glob`, `grep` | `pattern,path?`；`pattern,path?,include?` | 对应 CC `Glob/Grep`。 |
| `subagent`, `subagent_fork` | `cwd?,description,prompt,agent_preset?`；spawn 可有 `provider?,model?,reasoning_effort?` | 对应 CC `Agent` 的委派语义；只能映已证等义字段，原 CC guard 要的 `subagent_type` 不在 DSH 输入中。 |
| `workflow` | `script,meta`，`meta.name/description` 必填 | 对应 CC `Workflow`；`script` 可用，DSH 没有 `scriptPath`。脚本约束不能未经实测按 CC 判。 |
| `todo_write` | `todos:[{content,status}]` | 对应 CC `TodoWrite` 的列表语义；原始 `todos` 保留。 |
| `web_search`, `web_fetch` | `queries:[string]`；`url` | 对应 CC `WebSearch/WebFetch`；只在单个 `queries` 字符串时可另给 `query` 别名，保留原始 `queries`。 |
| `working_directory` | `cd?`（省略为查询） | 无已核实的同名 CC tool，保留 DSH 名。 |
| `send_message`, `interrupt_agent`, `list_agents`, `list_subagent_models` | `{agent_id,message}`；`{agent_id}`；`{scope?}`；`{provider?,model?}` | DSH 子代理控制面；无可无损映射的 CC `Agent` tool input。 |
| `job_output`, `job_list`, `job_kill`; `get_goal`, `create_goal`, `update_goal`; `skill` | job id / goal id / skill name 等各自 schema | 保留 DSH 名；不当成 CC `Task`。 |
| `schedule_create`, `schedule_list`, `schedule_delete`, `schedule_update` | create 的 `prompt,title,after_seconds?/selector?`；list 无参数；delete/update 用 id | 已读 `unrestricted` preset 注册；无已核实的 CC 等价工具，保留 DSH 名。 |
| `ask_user_question`, `present`, `ralph` | `{questions:[...]}`；`{files:[{path,description?}]}`；`{objective,maxRounds?}` | 已读 preset 注册；无损 CC tool input 映射未核，保留 DSH 名。 |

当前 base/preset 中未见注册名 `Agent`、`Workflow`、`TodoWrite`、`WebSearch`、`WebFetch`、`delegate`、`multitask` 或 `task`。`subagent_codex`、`subagent_claude_code` 在已读 preset 里为 disabled；此句仅说明安装配置，未声称所有当前会话工具表相同。

## DSH v4 日志首行白名单核查

使用 Python 3.14 标准库 `compression.zstd` 只读现有 12 份 `session.v4.jsonl.zstd` 的第一行，程序仅输出 `type/version/id` 格式、`parentSession` 键是否存在及是否 null、`cwd` 是否绝对路径的聚合计数；没有输出或保留消息/命令。6 份顶层均为 `type=session, version=4, id=session-<uuid>, cwd=绝对路径`，并且 **`parentSession` 键缺失**；6 份子代理均为 `type=session, version=4, id=<uuid>, cwd=绝对路径`，`parentSession` 存在且非 null。因此顶层 read_header 不能要求该键存在且为 null；缺键应与 `session-<uuid>` 格式、版本及目录一致性共同判顶层，不能单凭缺键放行。

## harness 在 DSH 下的登记与限制

- 登记:全局 `~/.dsh/hooks/claude-code.json` 给 SessionStart、UserPromptSubmit、PreToolUse、PostToolUse、Stop、SubagentStart、SubagentStop 各登记一条 `python3 "<harness 仓库绝对路径>/dsh/cc_hooks.py"`;从 profile 的 `cordis.patch.yml` 删除 `projectDir` 后重启 DSH。调度器每事件现读 CC 用户设置、受 CC 信任记录控制的项目设置和启用插件,不在 DSH 配置手抄项目 hook。用户级配置由 owner 落盘,init 只打印说明与未信任提示。
- 调度器传 `HARNESS_HOST=dsh`、绝对 `CLAUDE_PROJECT_DIR` 和额外日志路径,`transcript_path` 为空。项目 settings 取启动目录,local settings 可按 CC 检查归主树,信任键先查 canonical 根再查启动路径祖先;hook 项目目录取会话启动目录,不随 working_directory 改变。
- 桥接没有 PermissionRequest、PostToolUseFailure、PreCompact、SessionEnd、StopFailure、Notification 事件,这些 CC hook 不能运行;启用的 preset 须能扫描 skill,只扫 `~/.dsh/skills` 的 preset 看不到项目 `.agents/skills`。
- 认领:DSH 顶层会话 ID 为 `session-<UUID>`,`会话:` 写调度器注入的完整 ID;前缀匹配须含 `session-` 加至少 8 位 UUID;接手进展里的短 ID 保留 `session-` 再取 UUID 前 8 位。会话状态看经调度器注入的看板,直调没有日志索引时不标状态。
- Stop:调度器按日志 `turn/start` 记录用户回合,强制继续触发的 UserPromptSubmit 不重置;同回合已阻塞后传 `stop_hook_active: true`,一回合最多一次,子代理不阻塞。
- 取证只读调度器传来的 v4 zstd 日志(`~/.dsh/sessions/*/<完整 ID>/session.v4.jsonl.zstd`),只算 append 的 tool/result,另核 Bash 退出码与终止标记;用 Python ≥3.14 的 `compression.zstd` 只读解压,Python <3.14、版本不符或读不到时跳过依赖取证的提醒,不回显命令正文。
