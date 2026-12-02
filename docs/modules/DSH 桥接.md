# DSH 桥接

- **负责** 为 DSH 宿主事件调度 Claude Code 的 command hook。
- **入口** `dsh/cc_hooks.py:main`。
- **职责交接** Task 展示交给 Task 与看板，结案和进展提醒交给 Stop 检查。全局登记和宿主协议见 [CC/DSH 本机 hook 事实核对](../../dsh/research_evidence.md#harness-在-dsh-下的登记与限制)，离线复现已安装的上游桥接用 `dsh/bridge_sim.mjs`。
- **依赖** Task 与看板提供「主工作树」和 DSH 会话 ID 识别。Stop 检查提供「本回合」。信任改动查「CC 项目信任」。
- **坑** 加转发事件前先查宿主参考的事件覆盖。宿主缺少的事件（如 PermissionRequest）在调度器里加名也收不到。
- **坑** 调度器的 Python 缺少 `compression.zstd` 时会静默跳过依赖日志的调度。排查无提醒时先核对运行版本。

<!-- 核对: 907fce3 -->
