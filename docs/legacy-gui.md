# 历史 GUI 方案（0.1.x，已停用）

此文档仅保留旧版说明和辅助功能示意图。当前安装请返回[主 README](../README.md)。

# Codex429-Whip

Codex 429 自动恢复助手（macOS）。当前是首版原型：已通过构建和离线测试，
**尚未验收真实 Codex 429 界面的按钮识别及自动恢复，不能把安装成功视为恢复功能已经可用。**

遇到截图中的 `exceeded retry limit, last status: 429 Too Many Requests` 后，
独立助手等待至少 **5 秒**，再点击明确的“取消暂停 / Unpause / Resume / 重试”按钮。
之后出现新的 429 请求错误时，继续同样的循环，直到你暂停或退出助手。
默认 1 秒检测一次，因此实际点击通常在发现错误后 5–6 秒；系统调度或界面响应慢时会更久。

这是一个**本地插件入口 + 独立菜单栏程序**。只有技能或 MCP 工具无法在模型会话已经停止时
自行继续执行；官方模型请求 Hook 也不能重启失败的请求。自动恢复由本机程序负责。

## 交给 Codex 安装

先从 [GitHub Releases 下载 macOS 安装包](https://github.com/TillyEndless/Codex429-Whip/releases/download/v0.1.0/codex-429-resume-macos-v0.1.0.zip)。
安装 ZIP 作为 Release 附件发布；仓库中的源码用于开发与检查。

解压整个 ZIP，把整个文件夹交给 Codex，说：

> 请阅读此文件夹的 README.md，安装并启动 Codex 429 自动恢复助手，同时登记本地插件市场。

Codex 运行以下命令即可，不需要修改提供商、模型、原有重试设置或项目实验配置：

```sh
python3 scripts/manage.py install --register-plugin --start
python3 scripts/manage.py status
```

也可以双击 `Install.command`。安装需要 macOS 12+ 和 Python 3.8+；已附带 Apple Silicon / Intel
通用程序，不需要下载依赖。源代码重新构建才需要 Apple Command Line Tools。
程序是本地 ad-hoc 签名，未做 Apple 公证；若系统提示阻止运行，需要由你按系统流程批准打开。

首次启动后，你需要亲自在 **系统设置 → 隐私与安全性 → 辅助功能** 中开启
**Codex 429 Resume**。这是助手读取错误提示并点击恢复按钮所需的权限。
菜单栏会出现 `429 ↻`。没有权限时显示“等待辅助功能授权”。

0.1.1 版会在菜单栏和本地 `status.json` 中报告具体检测状态：未识别到 429、未找到恢复按钮、
扫描超时、界面读取不完整等。`python3 scripts/manage.py status` 可查看最近一次状态及其时间戳。
已开启权限却不恢复时，先查看这些状态。更新本地签名程序后，macOS 可能需要重新确认辅助功能权限。
如果设置中的开关已开启，但新版 `status` 仍显示 `accessibility_trusted=false`，请在辅助功能列表中
移除旧的 Codex 429 Resume 条目，再用加号添加实际安装位置的新版程序并开启。仅切换旧开关可能不足以
更新旧版本的授权。默认安装位置和不可写时的回退位置见下方“暂停、配置与卸载”。

下图红框标出了需要开启的 **Codex 429 Resume**，右侧开关应为开启状态：

![macOS 辅助功能设置：红框标出 Codex 429 Resume 及已开启的权限开关](images/macos-accessibility-codex429-resume.png)

安装器将市场条目合并进 `~/.agents/plugins/marketplace.json`，保留其他插件并保存备份。
稍后重启 Codex/ChatGPT 后，可在本地插件市场找到安装入口。
**助手启动后就独立工作，无需现在重启正在工作的 Codex。**

## 工作边界

- 每次只检查目标 App 当前选中的窗口；不会切换聊天、翻历史记录或向聊天发送消息。
  可在 App 处于后台时尝试恢复，但窗口必须未最小化，目标控件必须在屏幕范围内并可通过辅助功能访问。
  它不是所有后台会话的服务器级守护程序。
- 必须同时识别出一个完整的英文 429 重试耗尽提示，以及一个可用的明确恢复按钮。
  窗口或按钮不明确、只有 Thinking 而没有恢复按钮、App 不暴露辅助功能元素时，不会点击。
  通用“Continue / 继续”、授权按钮和发送按钮不在默认名单中。
- 同一报错（包括 request id）最多点击一次；成功点击后，下一次**新的** 429 才重新计时。
  保留旧报错的界面不会被每 5 秒反复点击。人工恢复、切换窗口或界面状态变化会取消待执行点击。
- 只负责恢复已停止的会话，不主动停止正在运行的任务，不修改 Codex 程序文件，不代理网络请求。
  实际限流没有解除时，后续请求仍可能返回 429。
- 不截图、不读剪贴板、不上传数据；事件日志仅记录时间和事件名，本地状态仅记录权限、计数及状态码，
  不保存聊天文本或请求 ID。程序会按 Electron 官方接口请求启用辅助功能树，此操作仍要求已有 macOS 授权。
- 检测依赖版本的界面文案和辅助功能树。**当前版本尚未完成真实 Codex 429 界面的点击验收。**
  构建、逻辑测试通过不等于已验证你当前客户端的恢复按钮；不能保证仅安装就能适配所有版本。

## 暂停、配置与卸载

菜单栏 `429 ↻` → “暂停自动恢复”可以随时停止循环。“退出助手”会结束进程，下次登录自动启动。
需要永久停用时执行卸载。

```sh
python3 scripts/manage.py stop       # 停止到下次登录；不会停止 Codex 自身
python3 scripts/manage.py start      # 重新启动
python3 scripts/manage.py status     # 检查助手进程登记，不检查目标 App 界面
python3 scripts/manage.py uninstall  # 移除助手、自启项和本地市场入口
```

仅从 Codex 插件目录卸载技能，**不会停止独立助手**。请先执行上面的卸载命令。
如果插件已经从市场安装，还需在 Codex 插件目录中卸载其缓存副本。
卸载保留设置、事件日志和市场备份，方便排查。

设置文件：`~/Library/Application Support/Codex429Resume/settings.json`。
可调整 `delaySeconds`（最小 5 秒）、检测间隔、App bundle ID 或明确的恢复按钮标签，修改后重启助手。
不要将授权/批准/发送或通用“继续”按钮加入名单。只有准确识别错误和恢复控件才应启用。
日志：同目录 `events.log`，自动轮转，最多两份各约 256 KiB。最近一次诊断状态保存在 `status.json`，
进程停止后状态可能过期，应结合 `updated_at` 与进程状态判断。

安装位置：`~/Applications/Codex 429 Resume.app`；
若该目录不可写，会自动安装到 `~/Library/Application Support/Codex429Resume/Codex 429 Resume.app`，无需 sudo。
自启项：`~/Library/LaunchAgents/local.codex429resume.helper.plist`。
没有管理员权限、网络服务或 API key 依赖。

## 源码与验证

```sh
./scripts/build.sh
./scripts/test.sh
python3 scripts/manage.py install --dry-run
```

安装后首次真实 429 的验收：把报错会话保持选中，确认菜单栏先出现等待状态，然后恢复按钮被触发，
会话实际重新运行。日志中的 `resume_AXPress_succeeded` 只表示系统接收了点击动作，
仍需观察会话实际状态。如果没有动作，先确认权限、窗口和准确按钮标签。
现有离线测试不覆盖真实客户端的辅助功能树，具体版本仍需完成上述验收。

官方能力依据：
[模型请求 Hook 的输出仅用于诊断](https://developers.openai.com/codex/hooks/#premodelrequest-and-postmodelrequest)、
[本地插件及市场格式](https://developers.openai.com/codex/plugins/build/)、
[Electron 的 macOS 辅助功能树启用接口](https://www.electronjs.org/docs/latest/tutorial/accessibility#within-third-party-software)。
