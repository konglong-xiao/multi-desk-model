---
name: codex-dispatch
description: 用本地 Multi Desk Model 工作台让 Codex 派发、跟进和独立验收 DSH 或 WorkBuddy 执行任务。用户指定执行端、模型，或要求监视、反馈、复核已派发任务时使用。
---

# Codex 派发

安装根目录由安装器绑定为 `@MODEL_DESK_ROOT@`。直接阅读仓库内的模板时，使用包含 `setup.ps1` 和 `model-desk-core/` 的仓库根目录。将该路径赋给 `$desk`，将 `$desk\model-desk-core` 赋给 `$worker`，用 `$worker\venv\Scripts\python.exe` 执行下列脚本。任务项目使用实际业务目录的绝对路径 `$project`。

1. 用 `workflow_settings.py --status` 和 `collaboration_status.py --project $project` 检查开关与就绪状态。需要打开后台时，显式运行根目录的 `打开模型工作台.ps1 -NoBrowser`。保留用户已有的 DSH 通道、模型和费用设置。
2. 把目标、必要上下文与可独立检查的通过条件写入 UTF-8 任务文件。用 `run_worker.py --list-models` 查模型注册 ID。先运行 `dispatch_task.py --project $project --engine dsh --model-id <ID> --kind <chat或edit> --task-file <文件> --preview`。用户选择 WorkBuddy 时使用 `--engine workbuddy`。预览通过且已有派发授权时，去掉 `--preview` 提交一次并保存任务 ID。
3. 用 `watch_tasks.py --project $project <任务ID>` 跟进原任务。对于 DSH 桌面通道，用 `dsh_live.py <任务ID> detail <事件游标>` 查完整事件。要在执行中反馈时，使用 `dsh_live.py <任务ID> feedback --turn <回合> --request-id <唯一标识> --text-file <UTF-8文件>`，再核对该标识的消费事件。提交结果未知时，先查原任务和原请求记录。
4. 取交付并独立检查实际产物和相关测试，按 `$worker\workflow-guides\review.md` 用 `review_task.py` 记录验收或整改。执行结束只表示产物可供检查。

参数与任务范围见 `$worker\workflow-guides\dispatch.md`。安装和通道区别见工作台根目录的 `README.md`。
