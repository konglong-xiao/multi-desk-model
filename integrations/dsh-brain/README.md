# DSH 主脑插件

此插件将 DSH 原生聊天接入工作台的共享主脑工具。需要已安装的 DSH 桌面应用和完整的工作台源码。插件包随仓库源码构建。

完成工作台安装后，从仓库根目录查看准备、检查和安装命令。

```powershell
$python = '.\model-desk-core\venv\Scripts\python.exe'
$installer = '.\model-desk-core\dsh_brain_desktop.py'
& $python $installer prepare --help
& $python $installer check --help
& $python $installer install --help
```

`prepare` 生成安装资料目录。启动工作台后，使用该目录执行 `check`。检查通过后，待执行任务结束并退出 DSH，再执行 `install`。保留安装资料目录，以便更新或卸载。
