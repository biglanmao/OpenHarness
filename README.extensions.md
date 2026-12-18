# OpenHarness 扩展和增强

> 本文件说明本仓库在 OpenHarness（上游）之上的定位、扩展与本地修改约定；不替代上游 `README.md` / `README.zh-CN.md`。

## 1. 定位与原则

本仓库是 OpenHarness 的 fork，在 `local-fixes` 分支上**直接维护对上游代码的修改**（hotfix、性能优化、资源加载重构等），同时支持以独立扩展包的方式增加新能力：

1. **允许直接修改上游代码**——`src/openharness/**`、`ohmo/**` 等上游跟踪文件可以直接改；每笔修改用独立 commit 记录，便于审查与回溯。
2. **扩展独立成包（可选）**——新功能/新通道也可以放在 `extensions/`（或独立仓库），可 `pip install -e` 单独升级；不强制要求所有改动都走扩展。
3. **上游同步需处理冲突**——同步上游时通过 `git pull` / `rebase` / `cherry-pick` 处理本地修改带来的冲突，不再承诺 `git diff upstream/main -- src/ ohmo/` 为空。
4. **上游 bug 可直接修**——修复或重构可直接落在上游实现中；需要隔离风险时再用子类化/包装。
5. **配置是唯一开关**——是否启用扩展通道、通道参数、白名单，全部由 `gateway.json` 决定。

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

## 3. 目录约定

```text
OpenHarness/                     # 上游仓库 + local-fixes 本地修改
├── src/openharness/             #   上游源码（含 local-fixes 修改）
├── ohmo/                        #   上游源码（含 local-fixes 修改）
├── README.extensions.md         # 本文件（新增）
├── docs/extensions/             # 扩展设计与计划（新增）
│   └── ohmo-multi-channel-plan.md
└── extensions/                  # 扩展代码（新增，独立可安装）
    └── ohmo_ext/
        ├── pyproject.toml
        └── src/ohmo_ext/
            ├── __init__.py
            ├── bootstrap.py     # 幂等安装运行时适配
            ├── compat.py        # 上游符号/版本检查，失配即报错
            ├── channels/
            │   ├── registry.py  # 通道注册表
            │   └── qq.py        # 示例：QQ 通道扩展实现
            ├── config.py        # gateway.json -> ChannelConfigs 投影
            ├── cli.py           # ohmo-ext 入口
            └── gateway.py       # 网关子进程入口（带 bootstrap）
```

当前阶段只有文档；代码目录在计划 M0/M1 落地时创建。

## 4. 使用方式（目标形态）

```bash
# 安装扩展（不触碰上游依赖）
pip install -e extensions/

# 所有命令走扩展入口，内部先 bootstrap 再转交上游 CLI
ohmo-ext gateway config
ohmo-ext gateway start
ohmo-ext gateway status
```

`ohmo-ext` 与原生 `ohmo` 的差异只有两点：

- 启动时调用 `ohmo_ext.bootstrap.install()`，把自定义通道注入 `ChannelManager`；
- `gateway start/restart` 拉起子进程时使用 `python -m ohmo_ext.gateway`，
  保证 detached 进程和 `execv` 重启后补丁仍在。

## 5. 扩展点（均为上游公开/稳定可观察符号）

| 扩展点 | 位置 | 用途 | 风险 |
| --- | --- | --- | --- |
| `build_channel_manager_config()` | `ohmo/gateway/config.py:29` | 把 `gateway.json` 的未知通道投影进 `ChannelConfigs`（上游用 `hasattr` 会静默跳过） | 中 |
| `ChannelManager` | `src/openharness/channels/impl/manager.py:17` | 子类化后追加注册通道，复用启停/分发逻辑 | 中 |
| `OhmoGatewayService` | `ohmo/gateway/service.py:35` | 注入自定义 Manager、接管子进程启动与原地重启 | 中 |
| `GatewayConfig.channel_configs` | `ohmo/gateway/models.py:17` | 任意通道的配置载体，无需改 schema | 低 |
| `BaseChannel` | `src/openharness/channels/impl/base.py:41` | 新通道实现 `start/stop/send` + `_handle_message` | 低 |
| 进度文案 | `ohmo/gateway/runtime.py:963` | 未知通道原样返回文本，可接受，不强制适配 | 低 |

上游关键事实（当前 `0.1.9`）：

- `ChannelConfigs` 允许额外字段（`ConfigDict(extra="allow")`），但只显式声明了
  `telegram/slack/discord/feishu/dingtalk/email/qq/matrix/whatsapp/mochat`。
- `ChannelManager._init_channels()` 是**硬编码 if 链**，新增通道必须注入，不能只改配置。
- `build_channel_manager_config()` 对未知通道 `continue`，所以“配了但不生效”是默认行为。
- 交互式配置向导只支持 4 个通道（`ohmo/cli.py:54`），QQ 等需要手改 JSON 或走扩展向导。
- 网关子进程和原地重启都写死 `python -m ohmo`（`ohmo/gateway/service.py:156,285`）。

## 6. 兼容性约定

- `compat.py` 在 bootstrap 前校验：上游包版本、目标模块存在、关键方法签名、`extra="allow"` 行为。
- 校验失败**直接抛错并提示期望的上游 commit**，禁止“看起来能跑”的静默降级。
- 扩展固定声明兼容的上游版本区间；升级上游时先跑 `pytest extensions/ohmo_ext/tests/test_upstream_compat.py`。
- 本地 `local-fixes` 热修（如 `qq.py` 的 `secret` → `app_secret`、插件资源加载重构等）直接保留在上游文件中；
  是否迁移进扩展按需决定，不要求恢复上游文件或使 `git diff upstream/main -- src/ ohmo/` 归零。

## 7. 文档索引

- [ohmo 多渠道扩展计划](docs/extensions/ohmo-multi-channel-plan.md) —— 首个要解决的问题、方案、里程碑与验收标准。

## 8. 状态

| 项 | 状态 |
| --- | --- |
| 扩展原则与目录约定 | 已确定（本文档） |
| ohmo 多渠道方案 | 设计完成，待评审 |
| `extensions/ohmo_ext` 脚手架 | 未开始（M0） |
| 上游兼容性测试 | 未开始（M1） |
