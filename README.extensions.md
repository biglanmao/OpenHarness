# OpenHarness 本地修改说明

> 本文件说明本仓库在 OpenHarness（上游）之上的定位与本地修改约定；不替代上游 `README.md` / `README.zh-CN.md`。

## 1. 定位与原则

本仓库是 OpenHarness 的 fork，在 `local-fixes` 分支上**直接维护对上游代码的修改**（hotfix、性能优化、资源加载重构等），具体约定如下：

1. **直接修改上游代码（唯一方式）**——`src/openharness/**`、`ohmo/**` 等上游跟踪文件可以直接改；每笔修改用独立 commit 记录，便于审查与回溯。
2. **上游同步需处理冲突**——同步上游时通过 `git pull` / `rebase` / `cherry-pick` 处理本地修改带来的冲突，不再承诺 `git diff upstream/main -- src/ ohmo/` 为空。
3. **上游 bug 可直接修**——修复或重构可直接落在上游实现中；需要隔离风险时再用子类化/包装。
4. **配置是唯一开关**——通道启用与参数、白名单等，全部由 `gateway.json` 决定。

## 2. 本地新增功能与修改（local-fixes）

- **插件资源加载分层重构（v2，`60962ed`）**
  - 新增清单字段注册与动态校验：`plugins/fields.py`（`register_plugin_field` / pydantic 动态模型 / `load_plugin_manifest`），内置字段由各资源域在 import 时自行注册。
  - 新增 L1 统一插件发现：`plugins/discovery.py`（一次扫描产出 `(manifest, path, enabled)`，slots 为绝对路径）。
  - 各资源域统一加载入口：`load_skills`、`load_commands_from_plugins`、`load_agents`、`load_tools`、`load_plugin_hooks_from_plugins`、`load_mcp_configs`。
  - 新增上层装配入口 `ui/resources.py`：`RuntimeResources`、`load_resources`、`legacy_resource_loader`、`v2_enabled`；默认仍走老链路，设置 `OPENHARNESS_RESOURCE_V2=1|true|yes` 后进程走 v2。
  - `ui/runtime.py` 保留基线 `build_runtime`，新增 `build_runtime_v2`、`RuntimeBundleV2`、`refresh_runtime_client_v2`，import 时按环境变量绑定入口。
  - `cli.py` 新增 v2 命令（`mcp list-v2`、`plugin list-v2` / `enable-v2` / `disable-v2`）；`commands/registry.py` 新增模块级 v2 `/plugin`、`/reload-plugins` handler；`prompts/context.py` 支持注入 `skill_registry`，`ohmo/gateway/runtime.py` 向 system prompt 传入 `bundle.skill_registry`。
  - 效果：v2 下每条消息插件加载 0 次（旧链路每条消息约 4 次 `load_plugins`）。
- **System prompt 性能优化（`68fe662`）**：`build_runtime_system_prompt` 的 `include_plugin_tools` 默认 `False`，只读取技能元数据，不 import 插件工具模块。
- **MCP 兼容修复（`5dc5ec6`）**：`mcp/client.py` 的 `_field` 支持 camelCase 属性（`inputSchema` / `structuredContent`），兼容 `mcp 1.x`。
- **ohmo gateway 退出修复（`1b7c609`）**：退出时关闭 `OhmoSessionRuntimePool` 中的 runtime bundle，避免 MCP stdio 子进程阻塞进程退出。
- **文件系统监控模块 `fs_watcher`（`d7659a6`）**：新增 `src/openharness/fs_watcher/`（`FileWatcher`、`FileWatcherSubscriber`、`WatchReceiver`、节流/去抖、软链与缺失路径兜底、`SubscriptionManager` 脏信号）；当前仅有模块与测试，尚未接入 runtime/gateway。
- **其他本地修改**：Feishu/Slack `react_emoji` 默认值修复（`a1aa37c`）、Dockerfile 构建文件（`889476c`）等。
