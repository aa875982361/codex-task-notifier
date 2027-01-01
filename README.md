# 在微信里远程使用 Codex | Codex Task Notifier

**一个 Codex，多人同时用。** 电脑上只需安装一次插件，大家用微信扫码绑定各自的项目，就能在手机上发任务、收提醒、看结果，无需复杂配置。

## 在国内，怎么用手机远程操作 Codex？

打开微信小程序「[code任务x助手](#微信端确认)」，复制[安装指令](#让-codex-安装并绑定)发给电脑上的 Codex。选择「单个项目」和「远程任务」，确认权限后用微信扫码绑定即可。

## 选择绑定范围

安装一次插件，绑定时可选以下范围。两种连接可以共存。

| 绑定范围 | 接收哪些任务 | 电脑端命令 |
| --- | --- | --- |
| 单个项目 | 指定目录和子目录，嵌套时最具体的绑定优先 | `python3 scripts/projects.py qr "/项目绝对路径" --mode notify` |
| 整个 Codex | 这台电脑上未单独绑定的项目，保留已有项目连接 | `python3 scripts/projects.py qr --machine --mode notify` |

在小程序复制安装指令，发给电脑上的 Codex，按提示选择范围和模式。上表以仅通知为例。开启远程任务后，整个 Codex 只能继续已有会话，从手机新建任务需要单独绑定项目。

从 0.12.0 起，在交互式终端运行 `python3 scripts/projects.py qr` 可先选范围再选模式。单个项目使用菜单显示的当前目录，请核对路径。显式指定目录（包括 `.`）或 `--machine` 可跳过范围选择。旧脚本在非交互环境下省略范围并指定模式时仍使用当前目录。

## 项目远程任务的会话权限

从 0.13.0 起，选择「单个项目」和「远程任务」后，在电脑上选择会话权限。普通和加密连接都支持。选择对该项目后续从手机新建的任务和远程续聊生效。整机连接、仅通知和隐私通知没有此选项。

| 电脑端选择 | 参数 | 执行方式 |
| --- | --- | --- |
| 自定义权限（默认） | `--permission custom` | 沿用 `workspace-write` 和 `never`，保留工作区写入限制，不弹出审批。 |
| 完全访问 | `--permission full-access` | 使用 Codex 内置的 `:danger-full-access` 和 `never`，可修改项目外文件、联网和执行命令，无需逐次审批。只向可信账号和服务开放。 |

**已绑定项目**无需重新扫码。在插件目录运行 `python3 scripts/projects.py permission`，按提示选择项目和权限。也可指定项目路径，在命令末尾加上表中的参数直接切换。用 `python3 scripts/projects.py list` 查看各项目当前权限。

```sh
python3 scripts/projects.py permission "/项目绝对路径"
```

**新绑定项目**可在交互式终端运行下方命令，先选权限再扫码。

```sh
python3 scripts/projects.py qr "/项目绝对路径" --mode remote
```

权限只写入本机项目绑定，不修改全局 Codex 设置。旧绑定和非交互式绑定未指定权限时使用自定义权限。手机和服务端不能指定该权限。升级后请确保新版 Agent 已启动。切换权限不会中断执行中的任务。若 Codex 返回的权限不匹配，插件不会发送任务内容。

## 结果端到端加密（可选，默认关闭）

新绑定默认使用普通连接，兼容原有扫码流程，服务器可读取结果，附件功能保持原样。绑定模式和加密选项都在电脑端 Codex 中选择。小程序只展示当前模式，已有连接保持原设置。普通扫码只需要 Python 3.9+，不需要 Node.js。

```sh
python3 scripts/projects.py qr "/目标项目绝对路径" --mode notify
```

若只想收到完成提醒且不上传内容，改用 `--mode private`。若要在手机上解密任务结果，通知服务和小程序需支持 V4，插件还要能找到 Node.js 18+。在插件目录运行下方命令。

```sh
python3 scripts/projects.py qr "/目标项目绝对路径" --mode notify --encrypt
```

需要远程任务时，将 `notify` 换成 `remote`。整机默认连接用 `--machine` 替代目录。已有普通连接不会自动升级，确认切换后可加 `--replace` 创建加密连接。

从 0.11.3 起，扫码或粘贴旧配置期间如果同一项目的绑定发生变化，插件会保留最新绑定并停止替换。其他项目同时新增的配置也会保留。

### 已有加密连接改用普通连接

从 0.11.2 起，仅传 `--replace` 不会关闭加密。确认今后结果可由服务器读取后，用下面的命令重新扫码。普通连接不会继承原密钥或解密旧记录。若还要换手机看历史，请先用下方恢复命令，保留原连接配置和密钥。替换后旧连接不会自动撤销。

```sh
python3 scripts/projects.py qr "/目标项目绝对路径" --mode notify --replace --no-encrypt
```

### 换手机、清除小程序数据或添加第二台手机

在原电脑的插件目录中，按原绑定范围选择一条命令。

```sh
python3 scripts/projects.py restore "/原项目绝对路径"
python3 scripts/projects.py restore --machine
```

保持窗口打开，在新手机用**原账号**登录小程序，点击「扫码绑定」，扫描本次生成的二维码并确认「恢复解密密钥」。完成后重新打开历史任务。原手机无需在线，已授权的其他手机仍能读取新结果。每台手机需要单独生成新的二维码，旧图片不能反复使用。

对已有加密连接重复执行原来的 `qr --encrypt` 命令也会恢复密钥。恢复不更改连接、权限、任务记录或会话。若曾在手机停用远程任务，请直接使用 `restore`。保留原连接，不要先解绑。原电脑的配置和密钥必须可用，服务端连接也必须尚未撤销。0.10.0 加密连接升级插件和小程序后也支持恢复。

电脑在 `~/.codex/result-keys/` 保存每条连接的密钥和续跑映射。请保护好电脑账号和本地文件。微信小程序使用加密缓存。私钥不会以明文发往服务器或写进二维码。二维码只在原电脑展示，五分钟内有效，请勿转发。首次绑定时，拿到有效二维码的人可能抢先绑定。以电脑提示完成为准。

**重置仅用于主动更换密钥。** 在加密绑定命令上同时加 `--replace --reset-key` 才会为已有加密连接生成新密钥和新连接。不会迁移旧结果，旧连接也不会自动撤销。旧密钥仍能解密既有密文，无法远程抹除其他手机已保存的内容。换人时请先确认旧连接的撤销和历史访问安排。

**保护范围**包括回复正文、模型、完整目录、会话和轮次原始编号。通知服务仍可看到绑定名称（默认取文件夹名或电脑名）、时间、状态、消息大小和会话关联。任务列表、微信和邮件显示通用提醒，点击小程序详情在本机解密。加密连接禁用输入和输出附件。电脑缺少密钥或 Node.js 时停止发送，不回退明文。未加 `--encrypt` 的连接沿用原行为。

远程命令和任务说明仍以明文交给服务端。启用远程执行仍需信任服务端和账号。如只需接收结果，建议选择 `--mode notify --encrypt`。此功能仅覆盖通知链路，不能改变 Codex 本身或其他已安装插件的数据处理方式。

## 让 Codex 安装并绑定

把下面这句话发给 Codex。

> 请按 https://github.com/aa875982361/codex-task-notifier 的说明安装或更新微信任务插件，保留已有连接，先让我选择绑定范围（整个 Codex 或单个项目），再选择模式（仅通知、远程任务或隐私通知，前两种可选结果端到端加密），若为单个项目开启远程任务，请说明风险并让我选择新建和续聊的会话权限（自定义权限或完全访问），再在电脑上生成绑定二维码并等待扫码。

### 给执行安装的 Codex

1. 先检查 `codex plugin list --json` 和 Python 3.9+。已有可用的 0.13.0 或更新版本时直接复用。结果加密另需 Node.js 18+。已有其他来源的同名插件时更新原来源，避免启用两份 Hook。保留用户已有连接，不打印令牌或配置文件。
2. 首次安装使用下面的命令。已添加本仓库的插件市场时，将第一条替换为 `codex plugin marketplace upgrade codex-wechat`。使用第二条命令返回的 `installedPath` 找到 `scripts/projects.py`。安装或升级后用实际安装目录运行 `python3 scripts/hook_health.py`。如有提示，请让用户在 Codex 的 `/hooks` 中审查并确认。
3. 先请用户选择「整个 Codex」或「单个项目」，再选择下表中的一种模式。用户已指定的范围和模式无需再问。整个 Codex 仅覆盖本机未单独绑定的目录，用 `--machine`，不传路径。单个项目使用用户指定的项目绝对路径，指定当前项目时先记住路径，目录不明确时请用户确认。新连接仅在用户明确要求加密时添加 `--encrypt`，不支持加密时停止。不要代选范围或自动开启远程操作。
4. 单个项目选择远程任务时，说明上表两种权限的影响，请用户选择自定义权限或完全访问，按选择加 `--permission custom` 或 `--permission full-access`。只有用户明确选择完全访问才能启用。已有项目只改权限时使用 `permission` 命令，保留原绑定，无需生成二维码。
5. 若用户要看历史结果或更换手机，按原绑定范围使用上方 restore 命令，禁止自动解绑或重置。新绑定用下方对应模式的命令生成二维码。加密连接请仅在电脑本地打开二维码，切勿将图片发到对话或上传到远端。保持命令运行并等待扫码结果。以实际安装路径和之前记下的项目路径替换示例。不要把仓库或插件目录误当成用户的项目。不要在用户未确认时替换已有绑定。

```sh
codex plugin marketplace add aa875982361/codex-task-notifier
codex plugin add codex-task-notifier@codex-wechat --json
```

| 电脑端选择 | 参数 | 微信端可用功能 |
| --- | --- | --- |
| 通知并允许远程任务 | `--mode remote` | 查看结果、在绑定项目新建任务、继续原会话。可修改文件和执行命令，只授权给可信用户。 |
| 仅通知 | `--mode notify` | 接收任务提醒和结果，不能下达任务。 |
| 加密结果通知 | `--mode notify --encrypt` | 在扫码手机查看结果，停用附件。 |
| 加密结果与远程任务 | `--mode remote --encrypt` | 可执行远程任务，结果加密。远程指令仍由服务端明文处理，停用附件。 |
| 隐私通知 | `--mode private` | 仅接收完成提醒，不上传结果、目录和模型。 |

```sh
python3 "<installedPath>/scripts/projects.py" qr "/绝对路径/目标项目" --mode notify
```

在 Windows 上用 `python -X utf8` 代替 `python3`。交互式终端省略 `--mode` 时，原菜单 1–3 分别为远程任务、仅通知和隐私通知，4–5 分别为结果加密的远程任务和仅通知。显式传入 `--encrypt` 或 `--no-encrypt` 时，只列出符合条件的选项。没有图形界面时加 `--no-open`，普通模式可向用户展示命令输出路径对应的 PNG 图片，加密模式只告知本地路径。整机模式省略目录，改用 `qr --machine --mode notify` 并按用户选择替换模式。整机连接只覆盖未单独绑定的目录，允许远程时只能继续已有任务。项目远程任务需要已登录的 Codex CLI。

### 微信端确认

打开 **code任务x助手** 支持电脑选模式的版本，登录后点「扫码绑定」。核对名称和权限，确认绑定即可。二维码有效期为 5 分钟，只能使用一次。电脑收到结果后自动保存连接并删除临时图片，远程模式会启动 Agent。若需微信提醒，请允许通知并保留订阅次数。无需在小程序填写配置或复制 Webhook。

<p align="center">
  <img src="docs/images/code-task-x-assistant-miniprogram.jpg" width="280" alt="code任务x助手小程序码">
</p>

## 使用与兼容性

当前版本默认连接测试服务。自建服务请通过 `--api` 或 `CODEX_PROJECT_API` 填写与小程序匹配的完整通知 API 地址（以 `/notifications/v1` 结尾）。旧版已绑定项目继续生效，旧版配置行仍可通过 `bind` 导入。

- 配置保存在 `~/.codex/codex-task-projects.json`，包含私密令牌。匹配依据是任务的工作目录，优先选择最具体的真实目录，未绑定目录沿用原配置。投递失败不会改发给默认账号。配置损坏或无法判断工作目录时，插件会暂停本次投递。
- 通知记录从绑定后开始，不导入旧会话。更换接收人后，新完成的回合会发给新接收人，包括在旧会话发起的回合。切换前建议完成正在执行的任务并另开会话。接收人此前已收到的记录仍在原账号。
- 换人时先在小程序撤销旧项目，再运行 `python3 scripts/projects.py qr "/Users/me/work/shop" --replace` 让新用户扫码。解绑用 `python3 scripts/projects.py unbind "/Users/me/work/shop"`，之后新通知恢复上级目录或默认配置。已注册的远程令牌固定在首次绑定，解绑后重新绑定请使用新配置。
- 同一项目按顺序执行，不同项目可以并行。远程项目任务通过 `codex app-server` 新建或继续会话，禁用此次 CLI 的 hooks，由 Agent 单独回传最终答复。关闭远程操作后停止领取新任务，已启动的进程可能继续执行。
- 从 0.6.1 起，小程序新建的项目任务保存在执行电脑的 Codex 聊天记录中。桌面端和插件需使用相同的 Codex 主目录。续聊沿用原会话，不会把消息插入当前打开的其他聊天。旧版 `codex exec` 任务仍可在小程序续聊，但不会自动出现在默认聊天列表。
- 升级后请等当前任务完成，再重启正在运行的旧 Agent。已有绑定无需重扫。项目任务需要支持 `thread/start`、`thread/resume` 和 `turn/start` 的 Codex CLI，已在 0.173.0 验证。
- 本版按项目选择会话权限并校验启动目录。目录路由无法隔离整台电脑的读取权限、历史会话、凭证或外部工具。只向可信用户开放远程操作。

## 桌面会话与进度（0.7.4）

macOS 和 Linux 默认只更新侧栏，不自动打开新对话。桌面端与插件连到同一个本地服务时，桌面端会收到新会话、标题和状态事件。插件不切换当前对话，不模拟刷新快捷键。Windows 仍默认等新任务成功完成、独立进程退出并释放会话后自动打开一次。

### macOS 和 Linux 启用侧栏同步

如果在电脑上查看会话后，手机继续任务时提示会话被占用，请等正在执行的任务结束，完全退出桌面端，按下方步骤通过共享服务启动，再从手机重试一次。仅切换窗口可能仍会保留会话写锁。不要手动删除锁文件。

从 0.11.1 起，项目 Agent 收到原会话写锁冲突时，会按 1、2、4、8、15、30 秒间隔重试恢复会话，等待时显示重新连接。提交前会重新检查项目绑定。持续占用会返回 `thread_busy`，不会另建会话或重复发送任务。可在 `~/.codex/logs/codex-task-media.jsonl` 按 `job` 查找 `job_phase` 和 `job_failed`。

1. 在运行 Agent 的 Python 3.9+ 环境安装 `python3 -m pip install websocket-client`。使用虚拟环境时，请确保插件 Agent 和启动器都能导入该依赖。
2. 已经设置过 `auto-open on` 的电脑会保留原设置。需要只更新侧栏时，在插件根目录执行 `python3 scripts/projects.py auto-open off`。
3. 如果桌面端已连接同一个本机共享服务，无需重启。否则请先完全退出桌面端，再用下方启动器打开。普通图标启动的桌面端可能继续使用独立连接。

```sh
# macOS 也可双击 scripts/start_sidebar.command
sh scripts/start_sidebar.command

# Linux 可指定桌面程序的实际路径，省略时在 PATH 中查找 codex-desktop
sh scripts/start_sidebar.command /path/to/codex-desktop
```

启动器只在用户手动运行时启动或复用本机 Codex 服务，首次运行可能由 CLI 安装服务组件。它会验证本机连接及 Codex 主目录，然后仅为此次桌面启动设置 `CODEX_APP_SERVER_USE_LOCAL_DAEMON=1`。桌面版本必须支持这个选项，且不能配置强制独立 CLI。启动器不结束已有会话，不修改系统全局设置。

没有共享服务、缺少依赖或连接失败时，插件会在提交前改用独立连接，继续执行任务且不跳转。此时或桌面端未接入相同服务时，侧栏可能仍需手动刷新。插件不会通过创建第二个任务来触发刷新。

### 自动打开和兼容性

- 各平台都可用 `python3 scripts/projects.py auto-open on` 恢复完成后自动打开，用 `off` 关闭。Windows 将 `python3` 换成 `python -X utf8`。开关仅在本机生效，无需重新绑定，手机不能更改。
- 自动打开需要注册 `codex://threads/<会话ID>`。开启后新任务使用独立进程，失败、超时或无法确认退出时不跳转。运行中手动进入可能提示“已在另一个应用中打开”。续聊不会自动打开或改名。
- 新会话使用提示词首行的前 48 个字符作为标题。支持 `project/list` 的版本在项目根目录唯一匹配时关联并校验项目 ID。旧版和没有唯一匹配的目录沿用工作目录。插件不会创建桌面项目或改写 Codex 数据库。
- 共享连接在收到回合 ID 后断开时，Agent 尝试按原回合查询结果。执行状态不明时不自动重发。启动脚本会对异常退出做有限次数的退避重启。0.6.1 升级到本版时需在旧任务完成后停止旧 Agent 并启动新版本。此后原地更新或新版本启动后，旧 Agent 会等已领取的任务结束再交接。
- 项目任务运行时，每轮心跳可附带任务编号、执行阶段和已用秒数。进度字段不含命令、提示词和中间输出。小程序与服务端升级后可在任务列表及续聊详情查看。

## 旧版整机连接兼容说明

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

旧版整机地址区分两种内容模式。

- 普通模式（默认）：Webhook 地址以 Token 结尾，上传 Codex 提供的 Stop Hook JSON，服务端可以展示任务结果。
- 隐私模式：Webhook 地址以 `/private` 结尾。插件在本机丢弃任务内容，只上传会话 ID、匿名投递 ID、完成时间和隐私标记。会话 ID 仅用于取消同一会话的待发送提醒。

模式写入 Webhook 地址，因此切换模式后必须重新生成配置并应用到 Codex。旧 Token 会立即失效；此前已经上传的任务不受影响。

## 从小程序发送任务附件

从 0.9.0 起，在微信小程序的「新建任务」选择允许远程执行的在线项目，即可随任务说明添加文件、图片、视频和音频。先升级通知服务和小程序，再更新并重启电脑 Agent。现有项目无需重新绑定。每个任务最多 9 个非空附件，合计不超过 100 MB。仅通知、隐私通知、整机配置和续聊不接收新附件。

附件下载和 Codex 执行共用 59 分钟，另留 1 分钟用于调度和结果回传。Agent 只从已绑定的通知服务下载当前任务的附件，逐个验证大小和 SHA-256。下载不完整时整轮不执行。原文件名只作说明，电脑会在临时目录生成独立文件名。常见图片（PNG、JPEG、WebP）同时作为图片输入交给 Codex，其余素材通过本地路径读取。处理音视频取决于执行电脑上的工具。临时文件在本轮结束后清理；需要后续使用时请在任务说明中要求保存到项目。会话记录可能保留附件名称、路径、图片和处理结果。

## 小程序预览图片和视频

0.7.0 起，普通通知和远程任务支持附件。需要 Python 3.9+ 和支持附件的通知服务。电脑不需要 MiniMax MCP、控制台账号或 OSS 密钥。更新后重启原有 Agent，让远程任务加载新版插件。

- 配置私有 OSS 时，图片和视频使用短时签名链接。五项私有 OSS 参数全空时，服务器可复用生成视频页的 MiniMax 账号上传图片和视频。所有已绑定并升级插件的电脑都可用，无需本地 MiniMax MCP。
- MiniMax 原文件公开可读，链接使用 64 位 SHA-256 文件名，视频另有随机 UUID 目录。图片保存在默认工作区素材库，视频临时文件可能在 24 小时后被清理，服务端会另存校验过的视频用于回看。仅上传适合公开的文件。分别设置 `CODEX_NOTIFY_PUBLIC_IMAGES=0`、`CODEX_NOTIFY_PUBLIC_VIDEOS=0` 可以关闭对应类型的公开上传。
- 0.8.0 默认读取本机会话中与当前会话 ID 和轮次 ID 同时匹配的生成完成记录。支持 Codex 图片和视频生成工具提供的本地保存路径，以及有明确输出文件和执行时间的简单 FFmpeg、ImageMagick 渲染命令。远程任务同时接收 app-server 的生成完成事件。无需最终答复引用附件。
- 新增的自动收集不会按目录或修改时间寻找图片，不从输入图、预览、命令输出或外部 URL 提取附件。缺少可靠生成记录的工具、复杂脚本或云端视频可能无法自动识别。Stop 最多检查会话记录末尾 96 MiB，读取预算 1.5 秒，过长的轮次可能漏掉较早的附件。
- 保留原有的最终答复引用功能，包括 Markdown 本地链接、反引号路径和单独占一行的绝对路径。显式引用可包含已存在的文件。设置 `CODEX_NOTIFY_LINKED_MEDIA=0` 只发可核实的生成结果，或用 `CODEX_NOTIFY_AUTO_MEDIA=0` 关闭自动收集。
- 两种存储都支持 PNG、JPEG、GIF、WebP、MP4、M4V、MOV 和 WebM。每份最多 100 MB（104857600 字节），每轮按文件身份去重后最多 64 份。手机能否播放取决于系统解码能力，视频优先使用 H.264 MP4。
- 默认范围是绑定的项目目录（整机连接限当轮工作目录）和当前会话的 `$CODEX_HOME/generated_images/<session_id>`（默认在 `~/.codex` 下）。可在启动 Codex 和 Agent 的环境里设置 `CODEX_NOTIFY_MEDIA_DIRS`，用系统路径分隔符列出额外允许的绝对路径，例如专用的临时渲染目录。macOS/Linux 使用 `:`，Windows 使用 `;`。仅指定愿意与接收者共享的目录。其他项目绑定下的文件、超限文件、非媒体文件和外部 URL 会跳过。
- 回复文字先送达，电脑收到服务端确认后再后台直传附件。上传失败保留文字。设 `CODEX_NOTIFY_MEDIA=0` 可关闭附件。隐私模式和会话活动事件不读取或上传附件。

### 上传日志、恢复和补传

- 本机日志为 `~/.codex/logs/codex-task-media.jsonl`。按 `trace` 或 `task`、`index` 关联识别、跳过原因、服务端状态码、发送字节数、失败阶段和重试。发送进度以客户端读取字节计，只有 `ready` 表示服务端确认。日志不写入签名地址、Webhook 密钥、完整路径或回复内容。每份约 5 MiB，保留一份轮换日志。
- 收到上传许可后，插件在 `~/.codex/task-media` 写入仅本机使用的队列，含文件路径、身份、大小、时间和目标地址摘要。成功即删除对应任务清单，失败清单在 7 天后由队列清理。重启 Agent 时自动恢复中断的队列。补传重新校验绑定、目录权限和文件身份，已替换或改动的文件会跳过。
- 每次上传最多尝试三次。新服务端和插件配合时，任务详情显示进度状态，失败后可点「重新上传」。原电脑需保持在线，失败队列每 30 秒检查一次重试请求，不需要开启远程执行权限。私有 OSS 支持大于 5 MiB 的文件分片续传。单次 PUT 和 MiniMax 可从待确认阶段恢复，在传输途中断开则重传该文件。
- 在插件目录运行 `python3 scripts/media_queue.py --list` 查看未完成任务，运行 `python3 scripts/media_queue.py --retry 任务ID` 立即重试。旧服务端仍受原有 30 分钟时限约束。
- 旧的纯文字任务可以在小程序中长按该轮「Codex」标题复制三个编号，再在原任务工作目录运行 `python3 /插件安装路径/scripts/media_queue.py --backfill 任务ID 会话ID 轮次ID`。仅补传该轮仍有本机生成记录的文件，不重发文字或通知。原始轮次 ID 必须与服务端一致。旧远程任务若只保留了调度编号则无法追溯。隐私任务、已隐藏任务和已有附件的任务不支持该操作。

## 可选远程操作

电脑选择“仅通知”时，不需要启动本地常驻程序。隐私模式固定为仅通知，因为服务端没有任务结果和工作目录，无法可靠继续任务。

在 Codex 中选择远程任务并在小程序确认绑定后，Agent 才会建立连接。启用本插件后，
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
Agent、桌面侧栏启动器和扫码绑定流程会通过 Codex `hooks/list` 只读检查三项 Hook。发现缺失、已修改、禁用或未受信任时，请打开 `/hooks` 审查并重新授权。插件不会自动信任。如果 SessionStart 本身被拦截，Codex 无法运行它来发提醒。此时可独立运行 `python3 scripts/hook_health.py` 检查。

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

普通通知包含事件元数据、工作目录、最终回复及符合上述范围的附件。自动收集仅在本机解析生成记录，插件不上传会话转录。若 URL 包含 token，请勿提交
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
