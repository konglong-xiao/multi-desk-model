# Multi Desk Model

Multi Desk Model 是一个在 Windows 上运行的多 Agent 协作工作台。Codex 或 DSH 作为主脑拆分任务、派发和独立验收，Pi、DSH、WorkBuddy 或 ZCode 负责执行。工作台集中配置模型和预算，并按项目显示任务进度、交付和验收结果。

## 一键安装

下载并解压整个项目，双击 [Install-Model-Desk.cmd](./Install-Model-Desk.cmd)。它会安装工作台依赖、注册 Codex MCP、导入派发 Skill，然后自动打开面板。

- Windows 10/11 64 位、PowerShell 7、Python 3.11+（已验证 3.12）
- Node.js、pnpm 10.26+、已安装的 Codex，以及所需执行端应用和自己的账号或 API 连接
- Python 依赖见 [requirements.txt](./requirements.txt)，Node 依赖见 [pnpm-lock.yaml](./model-desk-core/agent-runtime/pnpm-lock.yaml)

## Codex 主脑与 DSH 执行

一键安装会查找 DSH，找不到时可在弹窗里选择 `DeepSeek Harness.exe`。已有桌面通道会继续使用。初次安装时，如果 DSH 版本匹配、已初始化 desktop profile 且已退出，安装器会接入 [DSH 桌面执行通道](./integrations/dsh-desktop-executor/README.md)。其他情况下可使用普通 ACP 通道。

面板默认地址为 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。首次在面板选择项目和模型，启用协作。随后在新的 Codex 会话中说「用 DSH 执行，由 Codex 验收」。任务进度、停止和交付查看都在面板里，项目记录保存在各项目的 `.model-desk/`。

## 架构索引

仓库包含完整的面板和后台源码。浏览器与桌面共用本地面板服务，主脑经统一网关调用任务派发、执行和验收流程。

| 部分 | 代码入口 |
| --- | --- |
| 安装与启动 | [一键安装入口](./Install-Model-Desk.cmd)、[安装流程](./scripts/install-workbench.ps1)、[打开工作台](./打开模型工作台.ps1) |
| 页面与 HTTP 后台 | [面板源码](./model-desk-core/panel/)、[panel_server.py](./model-desk-core/panel_server.py) |
| Windows 桌面窗口和托盘 | [main.py](./apps/desktop/main.py)、[start.ps1](./apps/desktop/start.ps1) |
| 主脑工具与项目绑定 | [brain_mcp_server.py](./model-desk-core/brain_mcp_server.py)、[brain_gateway.py](./model-desk-core/brain_gateway.py)、[宿主插件](./integrations/) |
| Codex 主脑 | [MCP 服务](./model-desk-core/codex_mcp_server.py)、[派发 Skill](./integrations/codex/skills/codex-dispatch/SKILL.md)、[全局规则模板](./model-desk-core/workflow-guides/core.md) |
| 路由、派发与执行 | [model_router.py](./model-desk-core/model_router.py)、[dispatch_task.py](./model-desk-core/dispatch_task.py)、[execution_engines.py](./model-desk-core/execution_engines.py) |
| DSH 执行端 | [dsh_worker.py](./model-desk-core/dsh_worker.py)、[桌面通道客户端](./model-desk-core/desktop_executor_client.py)、[桌面通道服务端](./integrations/dsh-desktop-executor/executor-host.cjs)、[任务监视](./model-desk-core/watch_tasks.py) |
| 独立验收与项目记录 | [review_task.py](./model-desk-core/review_task.py)、[project_storage.py](./model-desk-core/project_storage.py) |
| 离线验证 | [测试入口](./scripts/test-offline.ps1)、[测试源码](./model-desk-core/tests/) |

本项目继承 [Gambler134201/multi-agent-collaboration](https://github.com/Gambler134201/multi-agent-collaboration) 的源码，沿用 [MIT 许可证](./LICENSE)。
