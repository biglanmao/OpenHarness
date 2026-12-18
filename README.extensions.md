# OpenHarness 扩展层（ohmo_ext）

> 本文件是**新增**的扩展说明，不替代、不修改上游的 `README.md` / `README.zh-CN.md`。
> 上游代码（`src/openharness/**`、`ohmo/**`、`pyproject.toml` 等）保持原样，以便随时与港大项目同步。

## 1. 定位与原则

本工作区在 OpenHarness（上游）之上做**纯扩展**：

1. **不改上游已跟踪文件**——包括 `src/`、`ohmo/`、`pyproject.toml`、`README*.md`。
2. **扩展独立成包**——新增代码只放在 `extensions/`（或独立仓库），可 `pip install -e` 单独升级。
3. **上游可随时同步**——`git pull` / `rebase` 的冲突面尽量为 0；扩展失效时能明确报错，而不是静默降级。
4. **上游 bug 用包装修复**——优先子类化 / 运行时适配，不直接改上游实现。
5. **配置是唯一开关**——是否启用扩展通道、通道参数、白名单，全部由 `gateway.json` 决定。

## 2. 目录约定

```text
OpenHarness/                     # 上游仓库，保持干净
├── src/openharness/             #   不修改
├── ohmo/                        #   不修改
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

## 3. 使用方式（目标形态）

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

## 4. 扩展点（均为上游公开/稳定可观察符号）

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

## 5. 兼容性约定

- `compat.py` 在 bootstrap 前校验：上游包版本、目标模块存在、关键方法签名、`extra="allow"` 行为。
- 校验失败**直接抛错并提示期望的上游 commit**，禁止“看起来能跑”的静默降级。
- 扩展固定声明兼容的上游版本区间；升级上游时先跑 `pytest extensions/ohmo_ext/tests/test_upstream_compat.py`。
- 已记录的本地 `local-fixes` 热修（如 `qq.py` 的 `secret` → `app_secret`）应逐步迁移进扩展，
  迁移完成后恢复上游文件，使 `git diff upstream/main -- src/ ohmo/` 归零。

## 6. 文档索引

- [ohmo 多渠道扩展计划](docs/extensions/ohmo-multi-channel-plan.md) —— 首个要解决的问题、方案、里程碑与验收标准。

## 7. 状态

| 项 | 状态 |
| --- | --- |
| 扩展原则与目录约定 | 已确定（本文档） |
| ohmo 多渠道方案 | 设计完成，待评审 |
| `extensions/ohmo_ext` 脚手架 | 未开始（M0） |
| 上游兼容性测试 | 未开始（M1） |
