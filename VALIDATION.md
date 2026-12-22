# v0.1.1 验证记录

- 已构建并验证本地 ad-hoc 代码签名：macOS 12+，arm64 / x86_64 通用程序。
- Swift 恢复策略：2,035 项断言通过，覆盖连续 1,001 次不同 429、等待满 5 秒、旧报错去重、人工恢复与窗口切换取消计时，以及扫描不完整、按钮重建、重新验证取消和相同请求 ID 去重。
- 已复现旧版回归：同一错误的按钮重建后，等待满五秒仍返回 idle；修正版在同一场景返回 press。该离线回归不等于已确认线上失败的唯一原因。
- Python 安装器：9 项测试通过，覆盖安装/升级/卸载、保留设置及其他市场条目、冲突/格式异常保护、备份保护、~/Applications 不可写时的用户目录回退，以及从 Git checkout 安装时排除 .git。测试使用临时目录及模拟 launchctl。
- 插件清单通过 Agent Plugins 1.0.0 官方 JSON Schema 验证；SKILL.md 通过 skill-creator 校验；shell 脚本通过语法检查。
- 安装 dry-run 通过；已在 macOS 上验证安装及 LaunchAgent 进程运行。0.1.1 更新后诊断快照正确报告 permission_missing / accessibility_trusted=false，需由用户重新授权新版。Codex 当前版本的控件识别和实际恢复点击尚未验收。
- 扫描现在使用后台串行队列与批量属性读取；按 Electron 官方文档请求 AXManualAccessibility。超时或读取不完整只会取消当前计时，不再把待恢复报错永久标记为已处理。未完成或有歧义的扫描仍不会点击。

因此这是具备离线验证的首版实现；用户授权后仍需按 README 完成一次真实 429 验收。
`AXPress` 返回成功仅证明系统接收动作，不证明模型请求已经成功恢复。
