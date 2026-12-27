# 架构设计

> 仓库规则：先完成全部操作，再提交并推送到 `origin/main`；每次修改都必须提交并推送。面向用户和仓库访客的说明必须使用中文（`AGENTS.md` 这类代理内部记录不受此限）。

## 目标与边界

`sshtm` 管理需要长期存活的 SSH TCP 端口转发，提供两个入口：

- **桌面应用（主入口）**：PySide6/Qt Quick 桌面界面 + 常驻后台引擎。配置存 SQLite，凭据存系统凭据库，适合个人在 Windows 上日常使用。
- **CLI 守护进程**：`sshtm` 命令管理 TOML 配置，后台进程通过本机回环 HTTP JSON 控制接口在线操作，适合作业系统、脚本和无界面环境。

两者共用 SSH、转发监督、退避与日志的核心模块，但进程模型、持久化方式和连接共享模型不同。sshtm 不替代 sshd，不修改服务端转发策略，不注册系统服务，也不提供远程管理接口。

## 桌面应用架构

```
桌面用户
  │ 鼠标 / 键盘 / 托盘
  ▼
Main.qml (ApplicationWindow, FluentWinUI3, 原生标题栏)
  ├── 侧栏：ItemDelegate 导航、引擎状态卡、关于
  ├── StackLayout：TunnelPage / LogPage / SettingsPage
  ├── TunnelDialog、删除确认、关于 Dialog
  └── ToastHost（右上角通知）
        │ QML 属性 + 槽 + 信号（QmlBridge）
        ▼
QmlBridge (gui/bridge.py)  +  UiTheme (gui/theme.py)  +  autostart.py
        │ 350 ms 轮询 list_tunnels()/statuses()、日志、信任记录
        ▼
AppService (app.py, GUI 线程)
  ├── TunnelStore      store.py         SQLite 非敏感字段
  ├── SettingsStore    store.py         settings.json
  ├── credentials      credentials.py   keyring（服务名 sshtm.gui）
  └── Engine           engine.py        后台线程 sshtm-engine（独立 asyncio 循环）
        ├── 每 0.6 s 或 wake()：SQLite ↔ 内存 _records 对账
        ├── 每条启用隧道：ServerSupervisor (runtime.py) + 一条 SSH 连接
        ├── ssh.py：认证、ssh_config、ProxyJump、主机密钥策略、保活
        ├── TrustStore data_dir/known_hosts.json
        └── RingBufferHandler + RotatingFileHandler（GUI 日志）
```

### 界面层

- `Main.qml` 是原生 `ApplicationWindow`，标题栏由 Windows 绘制；内容区左侧为导航栏，右侧为页面 `StackLayout`。页面切换由 `currentPage` 属性控制。
- `TunnelPage.qml` 使用 `ListView` + 卡片展示隧道，`TabBar` 负责筛选，`ComboBox` 排序；`TunnelDialog.qml` 基于 `Dialog`、`TextField`、`TabBar`、`ComboBox`、`Switch` 和 `FileDialog`。
- 控件来自 Qt Quick Controls `FluentWinUI3` 风格。该风格不含导航栏、卡片和通用图标库，所以外壳、状态徽章、进度式通知与卡片底板由 QML 基础元素组合；图标使用 Windows 图标字体，界面文字保持系统默认字体。
- `QmlBridge` 暴露只读属性 `tunnels`、`logs`、`engine`、`settings`、`trustedHosts`、`dataLocation`、`version`、`trayAvailable`、`closeToTray`，以及 `saveTunnel`、`setEnabled`、`deleteTunnels`、`reconnect`、`saveSettings`、`previewTheme`、`restoreSavedTheme`、`copyText`、`clearLogs`、`forgetHost`、`attachWindow` 等槽。所有值都是展示用数据，QML 不直接访问数据库或 SSH。
- QML 属性更新按签名去重：隧道配置签名包含 `(id, updated_at, enabled)`，状态签名包含状态、尝试次数、错误、错误类别、绑定端口、下次重试时间；日志按长度与最后一条记录签名判断。界面只在这些值变化时刷新。
- 主题由 `UiTheme` 驱动：`styleHints.colorScheme` 和 `QPalette.Accent/Highlight/Link/HighlightedText` 控制 FluentWinUI3 控件；`ui` 对象向 QML 提供表面、边框、文字和状态色。未保存的外观预览只改运行中的主题，不写设置文件。
- `ToastHost` 以 `QmlBridge.toast` 信号或页面 `notify` 信号显示顶部通知；托盘由 Python 的 `QSystemTrayIcon` 持有，只有开启 `close_to_tray` 才显示。

### 启动、关闭与线程

1. `sshtm.gui.__main__.main()` 解析参数，配置 GUI 日志，设置 Qt Quick 风格，创建 `QApplication`。
2. 打开 `TunnelStore`、`SettingsStore`，创建 `Engine` 并 `start()` 后台线程；`AppService` 载入设置并应用引擎参数。
3. 创建 `QmlBridge`（内部创建 `UiTheme`、轮询定时器和托盘），设置 `QQmlApplicationEngine` 的 `backend` / `ui` 上下文属性后加载 `Main.qml`；窗口显示后由 `attachWindow` 记录窗口供托盘恢复。
4. GUI 线程只做数据库/凭据库短操作和 QML 数据准备，不执行网络阻塞。所有 SSH 连接、转发、保活和重连都在后台线程的 asyncio 循环中完成。
5. 关闭窗口时由 QML `onClosing` 判断 `closeToTray && trayAvailable`：为真则拒绝关闭、隐藏窗口并显示首次托盘提示；否则调用桥接层 `quitApp()`。托盘「退出」也调用 `quitApp()`。
6. 事件循环退出后按顺序析构 QML 引擎、关闭桥接层、停止引擎。这样 QML 绑定在上下文对象仍有效时释放；随后 `Engine.stop()` 并发关闭所有监督器、监听和 SSH 连接。

### 数据与凭据

- `TunnelStore` 只保存非敏感字段；密码、私钥口令等秘密只通过 `credentials.py` 写入系统凭据库。桌面版服务名 `sshtm.gui`，用户名是隧道 UUID。
- `AppService.save_tunnel()` 是权威保存入口：字段校验、重名检查、凭据合并、先写凭据库再写 SQLite，SQLite 失败时回滚凭据。编辑时同认证方式的空密码/口令保留原值；切换认证方式丢弃旧凭据；删除隧道清除对应凭据。
- 桌面设置 `GuiSettings` 存在 `settings.json`，包含重连参数、主题、强调色、关闭到托盘和开机自启动；严格范围见 `store.py`。
- 桌面版数据默认为 `%LOCALAPPDATA%\sshtm`。Windows 下 CLI 守护进程默认共享这个状态目录，但使用不同文件名（`daemon.json`、`control.token`、`daemon.lock`、`logs/sshtm.log` 等）；两者都会使用 `known_hosts.json`。并行运行时建议给 CLI 指定独立 `--state-dir`。

### 对账式引擎

- `Engine` 只保存已启用隧道对应的 `_Record`。`_reconcile()` 停止已删除、已停用或配置变化的旧监督器，为新增或变化的启用隧道创建 `ServerSupervisor` 并发起连接。每条隧道独立 SSH 连接。
- `Engine._sync_status()` 从监督器读取状态并构造线程安全的状态字典：`connected`、`connecting`、`reconnecting`、`stopped`，以及尝试次数、最近错误、错误类别、下次重试时间和实际绑定端口。监督器尚未首次调度时报告 `connecting`，不误报停用。
- 手动重连先设置为 `connecting` 并对监督器调用 `request_reconnect()`；设置变更会把新退避参数写回引擎配置并请求重建。
- `viewmodel.py` 是纯展示层：类型、认证、状态和错误类别标签，路由文本与状态视图（`status_view`）供 QML 使用。
- 桌面引擎的一次启动不会调用 `sshtm` CLI 进程；CLI 守护进程与桌面版之间没有运行时联动。

### 设置与外观

- `QmlBridge.saveSettings()` 把 QML 表单 dict 转成 `GuiSettings`、校验、调用 `AppService.save_settings()`，随后重新应用主题、按需写入 HKCU Run 开机自启动项、同步托盘可见性，并把 `autostartError` 返回界面。保存失败不会改变服务中的设置。
- 外观预览通过 `previewTheme()` 同步修改 `UiTheme` 与系统调色板；离开设置页后若仍有未保存预览，桥接层恢复已保存外观。设置页重新加载时从 `AppService.settings` 读取，不依赖全局 QSettings。
- 字体不覆盖：UI 使用 Qt/Windows 默认字体；仅图标使用 Windows 图标字体。字号/字重是 QML 属性，不涉及字体族。

## CLI 与守护进程架构

```
用户 / 脚本 / 批处理
        │
        ▼
sshtm.cli ──► backend.Backend
                 ├── 守护进程在线：同步 HTTP JSON RPC（127.0.0.1:port / rpc，带令牌）
                 └── 守护进程离线：读改写 TOML（tomlkit 注释保留 + 原子替换）
                         │
                         ▼
             daemon.Daemon（一个 asyncio 事件循环）
               ├── ServerSupervisor × N (runtime.py)
               │     └── TunnelRuntime × M（每条启用的转发 worker）
               ├── ssh.open_connection()（认证、ssh_config、ProxyJump、主机密钥）
               ├── TrustStore known_hosts.json
               ├── 内存日志环 + 日志文件
               └── 控制接口（HTTP/1.1 + JSON，随机令牌）
```

### 进程与模块

| 模块 | 职责 |
| --- | --- |
| `config.py` | TOML 配置数据类、严格校验、序列化、脱敏、路径查找（`default_config_path` / `default_state_dir`） |
| `storage.py` | tomlkit 注释保留写回、原子写、示例配置 |
| `mutations.py` | 纯函数配置变更、批量端口生成、端口表达式解析；在线与离线共用 |
| `ssh.py` | 凭据解析、连接参数构造、ssh_config 身份/别名、ProxyJump、主机密钥校验、指纹与错误分类 |
| `backoff.py` | 带抖动的指数退避（可注入随机源） |
| `runtime.py` | `ServerSupervisor` / `TunnelRuntime` 连接与隧道监督状态机 |
| `daemon.py` | 控制接口、操作分发、`_mutate` 事务、启动/停止 |
| `client.py` | RPC 客户端、守护进程发现、后台启动/停止、控制令牌读取 |
| `backend.py` | CLI 的统一后端：在线走 RPC，离线改配置 |
| `cli.py` | argparse、全部子命令、输出格式与退出码；`gui` 转发到桌面入口 |
| `logutil.py` | 日志配置、环形缓冲、日志文件尾部读取 |
| `errors.py` | 异常类型和进程退出码 |

### 连接与隧道模型

- **一个服务端至多一条活动 SSH 连接**，同服务端的所有启用隧道共享；在线新增/重建单条隧道不重建 SSH 连接。
- **连接监督（`ServerSupervisor._run`）**：没有启用的隧道时保持 `idle`；需要时进入 `connecting` 并调用 `open_connection()`；失败记录 `last_error` 与 `next_retry`，按指数退避等待（等待可被配置变更、手动重连或停止唤醒）；成功后进入 `connected` 并启动隧道 worker；连接断开后按是否已稳定 `stable_after` 决定重置或递增退避。
- **隧道监督（`_tunnel_worker`）**：状态从 `pending/disabled` → `connecting` → `active`；建立失败进入 `retrying` 并按隧道级退避重试，不重建所属 SSH 连接；停止时先关闭监听并等待取消请求，再结束 worker。状态包含 `state`、`active_since`、`bound_port`、`retry_count`、`next_retry` 和 `last_error`。
- **动态端口**：`listen_port = 0` 时系统/服务端分配端口，实际端口在 `bound_port` 中报告。
- **配置事务**：每次在线写操作都在 `_mutate` 中深拷贝候选配置，在副本上校验并执行变更，原子写盘，再替换内存配置并应用运行时；任何一步失败都不留下部分变更。离线 CLI 也复用同一套 `mutations` 与校验。

### 配置与状态

- 配置默认搜索顺序：`--config` → `SSHTM_CONFIG` → 当前目录 `sshtm.toml` → 用户配置目录的 `config.toml`。
- 状态目录：`--state-dir` → `SSHTM_STATE_DIR` → Windows `%LOCALAPPDATA%\sshtm` 或 POSIX 的 `$XDG_STATE_HOME/sshtm` / `~/.local/state/sshtm`。
- 配置与状态分离：一个守护进程对应一个配置文件与一个状态目录。状态目录默认与桌面版共享，建议同时运行时给 CLI 独立目录。
- 服务端字段、隧道字段、凭据来源、ssh_config、ProxyJump、主机密钥策略和批量 JSON 语法详见 [configuration.md](configuration.md)。

### 控制接口

- 控制监听地址只允许回环；启动时生成 32 字节 URL-safe 随机令牌写入 `control.token`，正常退出时删除。`GET /health` 无鉴权，用于存活探测；`POST /rpc` 需要 `X-Sshtm-Token`。
- 请求格式为 `{"op": "<operation>", "params": {...}}`，响应为 `{"ok": true, "result": ...}` 或 `{"ok": false, "error": {"code", "message", "details"}}`。令牌比较使用常量时间比较；每个连接处理一个请求后关闭。
- 操作名对应 `Daemon.op_<name>`：`ping`、`status`、`list`、`get_config`、`logs`、`add_server`、`update_server`、`remove_server`、`add_tunnels`、`update_tunnel`、`set_enabled`、`remove_tunnels`、`restart_tunnel`、`reconnect`、`trust`、`untrust`、`shutdown`。
- 所有会改变配置的操作必须通过事务路径，并同步运行时；读操作返回当前配置/状态快照，`get_config` 对凭据脱敏。

## 共享核心

### 主机密钥校验

- `strict` 默认：把 `known_hosts` 参数交给 asyncssh（显式 `server.known_hosts` 或 ssh_config/默认 `~/.ssh/known_hosts`）。
- `accept-new`：使用空的 known_hosts 配合自定义 client factory，在认证成功后把 `(algorithm, SHA256 fingerprint)` 写入状态目录 `known_hosts.json`（键为实际连接的 `host:port`）；随后只接受与记录一致的密钥，不一致时拒绝且不覆盖。`sshtm trust SERVER` 可以在不登录的情况下抓取并固定主机密钥。
- `insecure`：不校验主机密钥，仅用于明确知晓风险的测试环境。
- 跳板机每一跳都遵循相同策略，并独立记录端点指纹。

### 错误分类

`ssh.classify_error()` 将连接、认证、协议层异常归一化为稳定的 `category`；`message` 是中文说明，不拼接密码、口令或私钥内容。

| category | 典型原因 |
| --- | --- |
| `host_key` | 主机密钥未知或不匹配（strict / accept-new） |
| `auth` | 密码错误、密钥不被接受、认证方式被禁 |
| `kex` | 没有共同算法 |
| `forward_failed` | 服务端拒绝转发、远端端口占用或监听策略禁止 |
| `timeout` | 连接、握手、认证超时 |
| `refused` | TCP 连接被拒绝 |
| `connection_lost` | 已建立的 SSH 连接断开 |
| `config_error` | 配置/凭据引用缺失或文件不可读 |
| `network` | DNS、网络不可达等 `OSError` |
| `ssh_error` | 其他 SSH 协议错误 |
| `error` | 未归类异常 |

### 退避与稳定判定

CLI 与桌面共享退避模型：`raw = min(max_delay, min_delay * factor ** failures)`，再乘以 `uniform(1 - jitter, 1 + jitter)`。CLI 默认值为 `1.0 / 30.0 / 2.0 / 0.2 / 10.0` 秒（最小/最大/倍数/抖动/稳定判定）；桌面设置页使用相同公式，默认 `8.0` 秒稳定判定，范围见界面说明。连接死亡或手动重连时按监督器的稳定存活时间决定退避计数是否重置。

## 测试对应

| 范围 | 测试 | 重点 |
| --- | --- | --- |
| 桌面数据层 | `tests/test_gui_store.py` | SQLite 存储与迁移、输入校验、设置校验、凭据合并、默认数据目录（假 keyring） |
| 桌面引擎 | `tests/test_gui_engine.py` | 真实 asyncssh 服务端与回显服务上的 remote/local/dynamic 转发、自愈、退避、信任、设置生效 |
| 桌面界面 | `tests/test_gui_qml.py` | 离屏加载真实 QML，驱动真实 `QmlBridge`/`AppService`/`Engine`；导航、对话框、批量操作、日志、设置、主题、字体与依赖检查（假 keyring） |
| CLI 与守护进程 | `tests/test_daemon_e2e.py`、`tests/test_cli_e2e.py`、`tests/test_config.py`、`tests/test_mutations.py`、`tests/test_ssh_helpers.py` | 在线/离线 CLI、进程内真实转发、配置事务、退避、凭据、ssh_config、跳板、错误分类 |
| OpenSSH 兼容性 | `tests/test_openssh_integration.py` | Win32-OpenSSH 的密钥/证书/加密私钥/ProxyJump/known_hosts 场景；需要 `SSHTM_TEST_SSHD`，否则跳过 |

所有测试中的 SSH 服务端与 OpenSSH 实例都是临时本地进程、随机端口和临时密钥，不触碰系统 sshd 配置；桌面界面测试不读写真实 Windows 凭据库或注册表。

## 设计决策摘要

| 决策 | 说明 |
| --- | --- |
| Qt Quick Controls `FluentWinUI3` + QML | 使用 Qt 6.12 自带官方风格与 QML 运行时，原生 Windows 标题栏和标准 WinUI3 控件；不引入第三方控件库。外壳与卡片由 QML 组合，便于统一主题与测试。 |
| 桌面引擎每条隧道独立 SSH 连接 | 单条隧道的启停/修改互不影响，状态和错误归属清晰；CLI 仍保持按服务端共享连接。 |
| 桌面引擎复用 `ServerSupervisor` | 复用已经实测的转发建立、保活、隧道级退避、ProxyJump 和主机密钥逻辑。 |
| 对账式声明同步 | SQLite 是桌面配置的唯一来源；GUI 只改库并唤醒引擎，不维护第二套运行时状态。 |
| SQLite + 系统凭据库分离 | 非敏感配置可查询/迁移，秘密由操作系统凭据库按隧道 ID 管理生命周期。 |
| 桌面与 CLI 默认共享状态目录但文件独立 | 两者可在同一用户下并存；为避免共享 `known_hosts.json` 的冲突，同时运行时应给 CLI 指定独立 `--state-dir`。 |
| TOML 配置与桌面 SQLite 数据分开 | CLI 可离线操作并保留注释，桌面不需要解析 TOML。 |
