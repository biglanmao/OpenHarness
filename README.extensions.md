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
- **其他本地修改**：Feishu/Slack `react_emoji` 默认值修复（`a1aa37c`）、Docker 容器构建文件（`889476c`、`3de7d4c`）等，详见第 3 节。

## 3. Docker 容器

仓库附带一套隔离开发/运行环境，文件位于 `docker/`：

- `docker/dockerfile`：基于 `debian:bookworm` 的镜像定义。
  - 已配置国内镜像源（apt / PyPI 清华源）、时区 `Asia/Shanghai`。
  - 安装基础工具、Node.js 26 + npm、`uv`，并固定 Python `3.15`。
  - 构建时从 `https://github.com/biglanmao/OpenHarness.git` 克隆并切到 `local-fixes` 分支，执行 `uv sync --extra dev` 安装全部依赖。
  - 默认工作目录 `/root/project`，入口 `/bin/bash`。
- `docker/docke-run.md`：构建与运行命令示例（文件名沿用原拼写，内容为 `docker pull` / `docker build` / `docker run`）。

使用方式（在 `docker/` 目录下执行）：

```bash
docker pull debian:bookworm
docker build --pull=false -t bookworm:ohmo .
docker run -itd --name openharness --network host \
  -v /path/to/project:/root/project \
  -v /path/to/data/.agents:/root/.agents \
  -v /path/to/data/.claude:/root/.claude \
  -v /path/to/data/.ohmo:/root/.ohmo \
  -v /path/to/data/.openharness:/root/.openharness \
  debian:bookworm-ohmo
```

说明：`docker run` 示例中的宿主路径已脱敏为 `/path/to/...`（见 `3de7d4c`），实际上机时替换为本机路径；`.openharness` / `.ohmo` 等目录挂载用于持久化配置、会话与记忆。

## 4. 长期维护（当前 OpenHarness fork）

当前仓库维护的是基于上游 [HKUDS/OpenHarness](https://github.com/HKUDS/OpenHarness) 的 fork（`origin = git@github.com:biglanmao/OpenHarness.git`，当前版本 `0.1.9`），长期维护基线为 `local-fixes` 分支：

1. **分支与远端**
   - `local-fixes`：唯一长期维护分支，所有本地修改在此提交，跟踪 `origin/local-fixes`；不直接向上游提交。
   - `main`：保留与上游同步的基线分支，不做本地定制。
   - 建议维护上游远端（当前未配置）：
     ```bash
     git remote add upstream https://github.com/HKUDS/OpenHarness.git
     git fetch upstream --tags
     ```
2. **跟进上游的节奏**
   - 定期（如每次上游发布或每周）检查上游 `main` 与 release notes，优先合入上游修复与安全更新。
   - 同步前先备份当前分支（如 `git branch backup/local-fixes-$(date +%Y%m%d)`），再执行：
     ```bash
     git checkout local-fixes
     git fetch upstream
     git rebase upstream/main   # 或按需 cherry-pick 指定提交
     ```
   - 上游更新优先合入，再重新验证本地修改；每项本地改动保持独立 commit，说明原因与验证方式，便于审查和回溯。
3. **冲突处理**
   - 上游文件允许直接修改，同步时按文件解决冲突；改动范围尽量小且聚焦，避免大范围重构抬高后续同步成本。
   - 冲突解决后运行 `git diff upstream/main --stat` 复核本地改动范围，确认没有夹带无关变更。
4. **测试与验证**
   - 合并上游或调整 `src/openharness/**`、`ohmo/**` 后，至少运行相关 pytest（如 `tests/test_plugins`、`tests/test_fs_watcher`、docker 沙箱相关测试）；涉及 gateway 退出、插件加载等高风险改动需在真实环境（容器 / 飞书）复测。
   - 用户验证通过后再提交/推送；不主动 force-push。
5. **Docker 镜像维护**
   - `docker/dockerfile` 中的基础镜像、Node.js、Python（当前固定 `3.15`）与上游 `pyproject.toml` 要求随上游升级同步调整；依赖源与版本固定项变更记录在提交说明中，并保持 `docker/docke-run.md` 示例可用。
   - 镜像变更后重新构建并验证 `uv sync --extra dev` 与基础命令可用。
6. **文档维护**
   - 本文件随功能与维护策略更新；上游 `README.md` / `README.zh-CN.md` 保持与上游一致，不做本地定制。
   - 新增的临时/设计文档默认不提交，明确需要时再纳入版本库。
