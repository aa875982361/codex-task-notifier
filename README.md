# Codex 任务微信通知插件（Codex Task Notifier）

Codex Task Notifier 是一个面向 Codex 的任务完成通知 Hook 插件。Codex 编程任务结束后，它会通过 Webhook 将结果发送到微信小程序，让你离开电脑时也能及时收到 **Codex 任务微信通知**，不必反复切回窗口查看任务是否完成。

## 功能特点

- **微信接收 Codex 任务通知**：任务完成后，通过微信小程序查看通知和任务结果。
- **支持远程继续任务**：可选开启远程操作，在小程序中授权后继续本机 Codex 会话。
- **避免过期提醒**：继续在同一会话输入时，自动取消尚未发送的上一条提醒。
- **隐私模式**：可只上报完成状态，不发送任务内容、工作目录、模型或回合 ID。
- **跨平台**：未启用项目绑定时，默认通知 Hook 支持 macOS、Linux 和 Windows，不依赖 Python、Node 或 `jq`。

适合正在寻找 **Codex 微信通知**、**Codex 任务完成提醒**、**Codex Hook 通知** 或 **Codex 远程操作** 工具的用户。

## 微信小程序

微信扫码使用小程序 **code任务x助手**，生成专属 Webhook 配置并接收 Codex 任务通知：

<p align="center">
  <img src="docs/images/code-task-x-assistant-miniprogram.jpg" width="280" alt="code任务x助手小程序码 - Codex 任务微信通知">
</p>

## 工作原理

每个主任务回合结束时，插件监听 `Stop` 事件；用户在同一会话继续输入时，插件监听 `UserPromptSubmit` 事件并取消尚未发送的旧提醒。邮件等下游通知由服务器统一分发。一个账号可以生成多份配置，每份配置只应放在一台电脑上。

## 小程序扫码绑定项目（0.5.0）

先升级测试服务和体验版。电脑上启用本版插件，安装 Python 3.9+。远程新建和继续项目任务还需要已登录的 Codex CLI，本地测试版本为 0.173.0。请先退出旧版 Agent，避免旧进程占用单实例锁。

1. 在目标文件夹告诉 Codex「为当前项目生成小程序绑定二维码」。也可以在插件目录直接运行下面的命令，把示例目录换成自己的项目路径。
2. 电脑会打开二维码图片，保留终端窗口。接收人在「code任务x助手」首页点「扫码绑定」，扫描后确认项目名并选择权限。需要新建任务时选择「接收通知并允许远程任务」。手机订阅微信提醒仍需允许通知并有剩余次数。
3. 确认后插件自动保存本机映射，远程模式还会启动 Agent。小程序可以切换项目、新建任务、查看列表、继续已有任务。二维码 5 分钟内有效，使用一次即失效，图片会在电脑收到绑定结果或超时后删除。

```sh
python3 scripts/projects.py qr "/Users/me/work/shop"
python3 scripts/projects.py qr "/Users/me/work/video" --notify-only
python3 scripts/projects.py list
```

Windows 使用 `python -X utf8 scripts/projects.py qr "D:\work\shop"`。不想自动打开图片时加 `--no-open`，终端会显示图片路径。用 `--notify-only` 可限制手机只能选择结果通知或隐私通知。二维码只包含临时配对码，电脑仅向服务端传递目录名，不发送完整路径。普通任务完成后仍会按原配置上传工作目录和结果。

当前版本默认连接测试服务。自建服务请通过 `--api` 或 `CODEX_PROJECT_API` 填写与小程序匹配的完整通知 API 地址（以 `/notifications/v1` 结尾）。旧版已绑定项目继续生效，旧版配置行仍可通过 `bind` 导入。

- 配置保存在 `~/.codex/codex-task-projects.json`，包含私密令牌。匹配依据是任务的工作目录，优先选择最具体的真实目录，未绑定目录沿用原配置。投递失败不会改发给默认账号。配置损坏或无法判断工作目录时，插件会暂停本次投递。
- 通知记录从绑定后开始，不导入旧会话。更换接收人后，新完成的回合会发给新接收人，包括在旧会话发起的回合。切换前建议完成正在执行的任务并另开会话。接收人此前已收到的记录仍在原账号。
- 换人时先在小程序撤销旧项目，再运行 `python3 scripts/projects.py qr "/Users/me/work/shop" --replace` 让新用户扫码。解绑用 `python3 scripts/projects.py unbind "/Users/me/work/shop"`，之后新通知恢复上级目录或默认配置。已注册的远程令牌固定在首次绑定，解绑后重新绑定请使用新配置。
- 同一项目按顺序执行，不同项目可以并行。远程项目任务通过 `codex exec` 或 `codex exec resume` 运行，禁用此次 CLI 的 hooks，由 Agent 单独回传最终答复。关闭远程操作后停止领取新任务，已启动的进程可能继续执行。
- 本版使用 `workspace-write` 并校验启动目录。目录路由无法隔离整台电脑的读取权限、历史会话、凭证或外部工具。只向可信用户开放远程操作。

## 默认机器配置

只需要配置一个变量。推荐将变量放入插件运行环境中：

```bash
export CODEX_NOTIFY_WEBHOOK_URL='https://notify.example.com/notifications/v1/hooks/codex/your-token'
```

也可以使用配置脚本，将链接保存为本机私有配置。macOS/Linux：

```bash
sh scripts/configure.sh 'https://notify.example.com/notifications/v1/hooks/codex/your-token'
```

Windows PowerShell（无需安装 Python）：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\configure.ps1 'https://notify.example.com/notifications/v1/hooks/codex/your-token'
```

Windows 上的 Stop Hook 使用系统自带的 Windows PowerShell 和 .NET；macOS/Linux 使用
POSIX `sh` 和 `curl`。隐私模式还需要 `sha256sum`、`shasum` 或 `openssl` 之一，用于本地生成稳定且低碰撞的投递 ID。未启用项目绑定时，默认通知不需要安装 Python、Node 或 `jq`。
Codex 通过 `commandWindows` 自动选择 Windows 命令。macOS 系统自带 `curl`；精简版
Linux 若未包含 `curl` 或隐私模式所需的 SHA-256 工具，需要由系统包管理器安装。

链接保存在 `~/.codex/codex-task-notifier.url`；macOS/Linux 配置脚本会将权限设为
`600`，Windows 文件位于当前用户的个人配置目录。环境变量
`CODEX_NOTIFY_WEBHOOK_URL` 优先级更高。事件类型由插件默认发送为
`codex.task.completed`，无需额外声明。配置值包含用户专属 Token，请勿公开分享。

生成 Hook 配置时可以选择两种模式：

- 普通模式（默认）：Webhook 地址以 Token 结尾，上传 Codex 提供的 Stop Hook JSON，服务端可以展示任务结果。
- 隐私模式：Webhook 地址以 `/private` 结尾。插件在本机丢弃任务内容，只上传会话 ID、匿名投递 ID、完成时间和隐私标记。会话 ID 仅用于取消同一会话的待发送提醒。

模式写入 Webhook 地址，因此切换模式后必须重新生成配置并应用到 Codex。旧 Token 会立即失效；此前已经上传的任务不受影响。

## 可选远程操作

新建普通模式配置时可以选择“仅任务通知”或“通知并允许远程操作 Codex”。默认仅通知，不需要安装或启动任何本地常驻程序。隐私模式固定为仅通知，因为服务端没有任务结果和工作目录，无法可靠继续任务。

只有用户在小程序中明确授权远程操作后，Agent 才会成功建立连接。启用本插件后，
Codex 在首次启动或恢复会话时会自动在后台启动 Agent，无需用户每次手动打开窗口。
Agent 不会安装为系统服务，也不会设置开机启动；只有 Codex 启动过后才会在本次
登录期间驻留。多个 Codex 任务共用同一个 Agent 进程。macOS 参考 Agent 需要本机
Python 3；Windows 的默认机器 Agent 仅使用系统 PowerShell 5.1。

以下命令保留为手动排障入口：

从 `codex-task-notifier` 0.3.0 起，小程序回复通过 `codex queue` 进入原会话，开始处理后可以在对话历史中看到这条用户消息。请先用 `codex queue --help` 确认本机 CLI 支持 `--resume`。升级插件后，退出旧的后台 Agent，再启动或恢复 Codex 会话。只收到通知时，可在实际插件目录检查 `scripts/start_agent.sh` 或 `scripts/start_agent.ps1` 是否存在。

```bash
# macOS
# 先进入实际插件安装目录
sh scripts/start_agent.sh
```

```powershell
# Windows PowerShell（原生 Windows Codex，不支持 WSL2）
# 先进入实际插件安装目录
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_agent.ps1
```

`start_agent.ps1` 特意保持为纯 ASCII，以兼容 Windows PowerShell 5.1 对无 BOM
UTF-8 脚本按系统代码页解码的行为。无需再使用 `Get-Content -Encoding UTF8 |
Invoke-Expression` 等绕过方式，直接使用上述 `-File` 命令即可。

Agent 复用本机已保存的 Webhook Token，只能领取属于这份配置的续跑请求。收到回复后，Agent 在原工作目录执行 `codex app-server daemon start`，按需启动或复用本地服务，再调用 `codex queue --thread <会话ID> --message=<回复> --resume`。首次启动时 Codex 可能在本机安装服务组件。Windows 支持原生 `codex.exe` 和标准 npm 安装。

入队成功后，任务完成仍以原会话的 Stop 通知为准。如果日志出现 `message was queued, but could not resume thread`，请打开原会话查看队列，避免重复提交。电脑必须保持登录、唤醒和联网。后台日志位于 `~/.codex/logs/codex-task-notifier-agent.log`。
首次安装或插件 Hook 内容变更后，Codex 可能提示审查 Hook；用户只需在 `/hooks`
中信任这份插件 Hook 一次。

该插件只负责本地 Hook 触发和 Webhook 投递，不保存 SMTP 配置，也不直接发送邮件。通知服务负责保存任务结果、邮箱验证和邮件订阅。

## Webhook 请求

普通模式在所有系统上都原样转发 Codex 提供的 Stop Hook JSON，以避免在缺少 JSON
运行时的客户端上使用不安全的文本解析。通知服务负责将它标准化为任务记录。旧版插件发送的
`codex.task.completed` 标准化结构仍由通知服务兼容。

```json
{
  "hook_event_name": "Stop",
  "stop_hook_active": false,
  "session_id": "session-id",
  "turn_id": "turn-id",
  "model": "model-name",
  "cwd": "/workspace/project",
  "last_assistant_message": "Codex 的最终回复"
}
```

请求头包含：

- `Content-Type: application/json; charset=utf-8`
- `X-Codex-Event: codex.task.completed`
- `X-Codex-Payload: hook-input`
- `User-Agent: codex-task-notifier/0.1.0`

隐私模式将 `X-Codex-Payload` 设为 `privacy-minimal`，请求体固定为：

```json
{
  "schema_version": "1",
  "event": "codex.task.completed",
  "privacy_mode": true,
  "session_id": "session-id",
  "delivery_id": "opaque-local-id",
  "occurred_at": "2026-08-06T00:00:00Z"
}
```

服务器返回任意 `2xx` 状态即视为成功。插件默认最多尝试两次，每次超时 7 秒；通知失败不会改变 Codex 任务结果。

## 隐私

插件只发送 Codex 提供给 Stop Hook 的事件对象，其中包含事件元数据、工作目录和
`last_assistant_message`，不读取或发送完整会话转录。若 URL 包含 token，请勿提交
`~/.codex/codex-task-notifier.url`。

隐私模式不会发送 `last_assistant_message`、用户输入、项目、工作目录、模型或回合 ID，但会发送会话 ID，用于在用户继续该会话时取消待发送提醒。
服务端会将最小载荷显示为通用的“隐私任务已完成”，无法从该记录还原任务内容。

`UserPromptSubmit` 在两种模式下都只发送最小活动载荷，不会发送 `prompt`：

```json
{
  "schema_version": "1",
  "event": "codex.session.active",
  "session_id": "session-id"
}
```

## 验证

```bash
python3 -m unittest discover -s tests -v
python3 ../../.codex/skills/.system/plugin-creator/scripts/validate_plugin.py .
```

Windows PowerShell 可直接检查 Hook 脚本语法；完整自动化测试在开发环境使用 Python 3：

```powershell
$errors = $null
[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path .\scripts\webhook_notify.ps1), [ref]$null, [ref]$errors) | Out-Null
if ($errors.Count) { $errors | Format-List; exit 1 }
```
