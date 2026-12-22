# Codex429-Whip

macOS 本机请求代理，v0.2.1。Codex 的 HTTP 请求先经过 `127.0.0.1`，上游返回 **HTTP 429** 时，代理等待至少 **1 秒**再重试同一请求；若服务端 `Retry-After` 或 `llm_provider-retry-after` 要求更久，则遵守较长等待。持续到成功、请求取消或服务停止。

重试发生在错误交给 Codex 之前。无需读取屏幕、辅助功能权限或点击按钮。**已经暂停的对话仍需手动恢复一次；配置是否被当前 App 加载，要以代理收到的真实请求计数为准。** 代理不能消除提供方配额限制。

## 安装

要求 macOS、Python **3.11+**，无第三方 Python 依赖。

下载 [v0.2.1 安装源码包](https://github.com/TillyEndless/Codex429-Whip/releases/download/v0.2.1/codex429-whip-macos-v0.2.1.zip)，解压后双击 `Install.command`，或将整个文件夹交给 Codex 按本文安装。安装包附带 `SHA256SUMS.txt` 校验值。

也可以克隆仓库：

```sh
git clone https://github.com/TillyEndless/Codex429-Whip.git
cd Codex429-Whip
python3 proxy/manage.py install --register-plugin
python3 proxy/manage.py status
```

也可以双击 `Install.command`；脚本会检查默认和 Homebrew 的 Python 版本。Apple 自带的旧版 Python 不适用。若默认 `python3` 过旧，可将命令中的 `python3` 替换为 `/opt/homebrew/bin/python3` 或本机 Python 3.11+ 的路径。

把整个文件夹交给 Codex 并说“按 README 安装并启动”也可以。**历史 v0.1.0 Release ZIP 是旧 GUI 版本，不包含此代理。**

当前安装器要求所选 `model_providers.<id>` 有独立 TOML 表、显式 `base_url`、Responses 协议以及 `supports_websockets = false`；不满足时停止并说明原因。它不会自动切换提供方、模型或鉴权。

安装器先启动代理并检查健康，再仅修改当前提供方的两个字段：

- `base_url`：改为含随机本地访问令牌的回环地址，原地址保存在私有备份中。
- `stream_idle_timeout_ms`：至少 24 小时，允许客户端等待较长的 429 冷却窗口。客户端仍有有限等待上限，不能保证一次请求永久等待。

模型、鉴权命令和其余设置保持原值；安装时不调用模型，不重启 Codex，不停止正在运行的 Codex 任务。新会话或客户端重新加载配置后才可能生效；如果请求计数一直为 0，应在当前任务结束后重新打开 App，再发起新请求验证。插件市场登记只提供安装入口，不负责加载代理配置。

## 验证和回退

```sh
python3 proxy/manage.py status
python3 proxy/manage.py disable    # 恢复本工具持有的配置字段，并关闭自启
python3 proxy/manage.py enable     # 重新启动并启用路由
python3 proxy/manage.py uninstall  # 停用并删除 LaunchAgent，保留备份和日志
```

`healthy=true` 只证明服务存活；`config_routed=true` 表示磁盘配置已指向代理。`requests`、`attempts`、`rate_limited` 分别统计进入代理的业务请求、上游尝试、收到的 429；健康检查不计入。只有真实 Codex 请求增加计数后，才能确认客户端已采用配置。

停用会保留后续用户对其他配置的修改；若用户已经更换 URL，就不会覆盖该 URL。停止代理前会先恢复它仍持有的路由。已经加载旧代理地址的客户端可能需要重新加载配置。仅在 Codex 中卸载插件，不会停止独立 LaunchAgent，应先执行 `disable` 或 `uninstall`。

运行文件、私有配置、原配置备份及轮转日志位于：
`~/Library/Application Support/Codex429Whip/`。
自启项：`~/Library/LaunchAgents/local.codex429whip.proxy.plist`。
本地配置包含访问令牌，不要公开上传；管理命令不会输出令牌或鉴权。

## 转发边界

- 仅重试**响应头阶段的 HTTP 429**。401、403、5xx、连接错误正常返回；HTTP 200 流中的错误事件和已经开始的部分响应不会重放。
- SSE 即到即转发；取消本地连接会取消等待和已连接的上游请求。初始 DNS/TCP/TLS 建连阶段的取消可能等待连接超时（默认 30 秒）。
- 默认最多 8 个并发上游请求，429 冷却由所有请求共享。不额外叠加连接错误重试。
- 回环监听、随机路径令牌、Host/Origin 校验限制本地访问；模型鉴权只发往原提供方。大请求可能临时写入私有目录，结束后关闭删除；请求体限制 128 MiB。
- 不保存聊天正文、响应正文、鉴权头或令牌到事件日志。日志仅记录事件和数值，轮转为两份各约 256 KiB。
- HTTPS 使用系统信任校验，支持环境中的 HTTP CONNECT 网络代理；不关闭证书验证。LaunchAgent 保留安装时的代理环境，修改系统代理后可能需要重新启用服务。
- 本机有权限的进程仍可能读取用户的私有配置；随机令牌不代替操作系统账户隔离。

旧版 GUI 源码保留用于历史参考，勿同时启用旧助手；[历史说明和红框辅助功能截图](docs/legacy-gui.md)。当前代理不需要该权限。

## 开发与验证

```sh
python3 -B -m unittest discover -s tests -p 'test_proxy.py'
./scripts/test.sh   # 也检查历史 GUI 逻辑，需要 Swift 工具链
```

测试使用本地模拟上游，覆盖 429 重放、等待窗口、请求取消、SSE、压缩和分块请求、访问限制、CONNECT 设置及配置回退。测试成功不代表真实提供方已解除限流，也不代表当前 App 已重新加载配置。

依据：[模型 Hook 的输出用于诊断](https://developers.openai.com/codex/hooks/#premodelrequest-and-postmodelrequest)、[Codex 提供方实现](https://github.com/openai/codex/blob/main/codex-rs/model-provider-info/src/lib.rs)。插件/技能本身不能在模型请求已停止后继续执行，此处由独立进程在请求层等待和重试。
