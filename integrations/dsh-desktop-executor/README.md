# DSH 桌面执行端

此插件安装在 DSH 的 desktop profile。它接收工作台的本机认证请求，在 DSH 内创建受任务权限约束的会话，并提供进度、事件详情、反馈和取消接口。插件版本 0.1.2 面向 DSH 0.2.2-rc.5；原会话额度切换依赖本机桥接声明的能力。WorkBuddy 与 TRAE 登录账户还需要对应宿主插件提供账号绑定能力。

## 安装

使用 [仓库根目录的一键安装入口](../../Install-Model-Desk.cmd)。首次安装桌面通道时，需要先让 DSH 初始化 desktop profile，再等正在执行的任务结束并完全退出 DSH。自定义 DSH 数据目录时，安装器沿用 `DSH_HOME`。

安装器在 DSH 数据目录构建插件包和备份 desktop profile 清单，并设置当前用户的 `MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG`。它指向包含认证令牌的本机连接文件。安装完成后工作台会打开，可以在 DSH 执行端卡片检查通道和模型。
