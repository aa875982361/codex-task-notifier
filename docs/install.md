# Codex 安装与绑定指引

保留现有连接，不打印密钥或配置。先记下用户要绑定的项目绝对路径，避免误绑插件目录。

1. 检查 Python 3.9+ 和 `codex plugin list --json`。已安装可用的 0.13.0 或更新版本时直接复用。升级沿用原来源，避免重复安装。首次安装执行下列命令，已有市场时将第一条换成 `codex plugin marketplace upgrade codex-wechat`。

   ```sh
   codex plugin marketplace add aa875982361/codex-task-notifier
   codex plugin add codex-task-notifier@codex-wechat --json
   ```

2. 在实际安装目录运行 `python3 scripts/hook_health.py`，按提示让用户在 `/hooks` 确认。Windows 使用 `python -X utf8`。
3. 让用户选择单个项目或整个 Codex，再选仅通知、远程任务或隐私通知。已有明确选择时直接沿用。整机远程只能续聊。普通连接会上传结果，附件可能公开可读。隐私通知只发提醒。用户明确选择结果加密时加 `--encrypt`，需 Node.js 18+，不支持附件，远程指令仍为明文。
4. 远程任务可修改文件、执行命令，仅授权可信用户。项目之间没有安全隔离。单个项目开启远程任务时，先说明自定义权限限制工作区写入范围，完全访问可修改项目外文件，两者均不逐次审批。让用户选择后加 `--permission custom` 或 `--permission full-access`，仅明确授权后才能使用完全访问。
5. 按用户选择执行绑定。以下为单个项目仅通知示例，整机用 `--machine` 替代路径，远程和隐私模式分别用 `remote` 和 `private` 替换 `notify`。指定服务地址时加 `--api` 和完整地址。

   ```sh
   python3 scripts/projects.py qr "/目标项目绝对路径" --mode notify
   ```

仅在本机展示二维码，保持命令运行并等待扫码确认。未经确认不替换绑定。换手机恢复密钥时使用 `restore` 加原项目路径或 `--machine`，不解绑、不重置密钥。
