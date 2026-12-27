# sshtm 桌面版使用与实现说明

> 仓库规则：先完成全部操作，再提交并推送到 `origin/main`；每次修改都必须提交并推送。面向用户和仓库访客的说明必须使用中文（`AGENTS.md` 这类代理内部记录不受此限）。

桌面版是 `sshtm` 的主要入口。界面用 QML 写在 `src/sshtm/gui/qml/`，由 `QmlBridge`（`src/sshtm/gui/bridge.py`）向界面提供数据并接收操作；持久化、凭据库、SSH 引擎等业务逻辑仍由 `AppService`、`Engine` 和 `store.py` 完成。

界面控件来自 Qt Quick Controls 的官方 **FluentWinUI3** 风格（Qt 6.12 / PySide6-Essentials）：`Button`、`ToolButton`、`TextField`、`ComboBox`、`Switch`、`CheckBox`、`RadioButton`、`TabBar`、`DoubleSpinBox`、`ItemDelegate`、`Menu`、`Dialog`、`ScrollView`、`ScrollBar`、`ToolTip` 等均由该风格绘制。该风格不包含 NavigationView、卡片控件、通用图标库和通知条，因此导航外壳、卡片底板、状态徽章、强调色色块和右上角通知由基础 QML 元素组合；图标来自 Windows 图标字体。界面文字全部使用 Qt/Windows 的默认 UI 字体，应用不对文字指定字体族，也不调用 `setFont`。

## 启动方式

| 方式 | 命令 / 说明 |
| --- | --- |
| 项目根目录批处理 | `start.bat [参数]`（优先用 `.venv\Scripts\pythonw.exe`，无控制台窗口） |
| CLI 子命令 | `sshtm gui [--data-dir DIR] [--db PATH] [--log-level debug\|info\|warning\|error]` |
| 专用入口 | `sshtm-gui [同上参数]` |
| Python 模块 | `.\.venv\Scripts\python.exe -m sshtm.gui [同上参数]` |
| CLI 批处理包装 | `scripts\sshtm.bat gui` |

启动流程：解析参数 → 初始化日志（内存环形缓冲 + 滚动日志文件）→ 设置 `QT_QUICK_CONTROLS_STYLE=FluentWinUI3`、调用 `QQuickStyle.setStyle("FluentWinUI3")` 并在设置 `QApplication.setQuitOnLastWindowClosed(False)` 后创建 `QApplication` → 打开 SQLite 与设置 → 启动后台 `Engine` → 创建 `QmlBridge` 和 `QQmlApplicationEngine`，注入 `backend` / `ui` 上下文属性 → 加载 `Main.qml` → 设置窗口图标。

退出时 `main()` 先释放窗口引用与 `QmlBridge` 的窗口引用，再销毁 QML 引擎（此时 `backend` 与 `ui` 仍存活，避免上下文属性先失效产生绑定警告），随后关闭桥接层的托盘与定时器，最后 `Engine.stop()` 停止全部隧道并退出进程。

## 数据目录

桌面版默认数据目录为 `%LOCALAPPDATA%\sshtm`（可用 `--data-dir` 或环境变量 `SSHTM_GUI_DATA_DIR` 覆盖）：

| 文件 | 内容 |
| --- | --- |
| `tunnels.sqlite3` | 隧道配置（非敏感字段）：名称、类型、SSH 主机/端口/用户名、监听与目标地址/端口、认证方式、私钥路径、ssh_config 文件、主机密钥策略、known_hosts 文件、跳板机、保活间隔、启用状态、创建/更新时间 |
| `settings.json` | 重连策略、主题、强调色、关闭到托盘、开机自启动 |
| `known_hosts.json` | `accept-new` 策略下记录的主机指纹（主机:端口 → 算法、SHA256 指纹、记录时间） |
| `logs/sshtm-gui.log` | 滚动日志文件（1 MB × 4）；界面活动日志同时保留本次运行最近 500 条 |

CLI 守护进程在 Windows 上默认也把状态目录放在 `%LOCALAPPDATA%\sshtm`，但使用 `daemon.json`、`control.token`、`daemon.lock`、`logs/sshtm.log` 等文件名；两者都读写 `known_hosts.json`。如果同时长期运行桌面版和 CLI 守护进程，请给 CLI 指定独立的 `--state-dir`，并避免两者管理同一组端口。CLI 的配置文件默认查找 `./sshtm.toml`、`%APPDATA%\sshtm\config.toml` 或显式 `--config`，与桌面版 SQLite 配置互不读取。

## 窗口与主题

- 主窗口为原生 `ApplicationWindow`，标题栏由 Windows 绘制（应用图标、标题、最小化、最大化、关闭）。应用内容从标题栏下方开始：左侧 232 px 导航栏 + 右侧 `StackLayout` 页面。默认 1280×860，最小 1080×700；100% 缩放时整个窗口（含标题栏与边框）约 1282×892。深色模式下 Qt 会同步切换原生标题栏的深色配色。
- 页面为 `TunnelPage.qml`、`LogPage.qml`、`SettingsPage.qml`，外加 `TunnelDialog.qml`、删除确认、关于对话框和 `components/ToastHost.qml`。侧栏使用 `ItemDelegate` 的 WinUI3 高亮状态。
- `theme.UiTheme` 统一管理外观：`Application.styleHints().setColorScheme()` 切换明暗；`QPalette.Accent / Highlight / Link` 与 `HighlightedText` 设置强调色；语义色（画布、侧栏、卡片、边框、文字层级、成功/警告/错误/信息色、悬停色）作为 QML 上下文属性 `ui` 暴露。修改主题或强调色时重新应用上述两项并 emit `changed`，已加载的控件与外壳同步刷新。
- 默认主题浅色，默认强调色 `#5E6AD2`；取值保存在 `settings.json`，不写入 SQLite。
- **字体**：正文、数字、标签全部沿用系统默认 UI 字体（Qt/Windows 默认字体），`theme.py` 不再设置应用字体；QML 中没有任何面向文字的 `font.family`。只有图标字形使用 Windows 图标字体（优先 `Segoe Fluent Icons`，Windows 10 回退 `Segoe MDL2 Assets`），字号和字重用于表达层级。
- 图标由 `icon.py` 用 `QPainter` 在启动时生成（圆角强调色底 + 双向转发箭头），用于窗口、任务栏和托盘，不依赖外部图片资源。

## 隧道页

- **统计卡**：全部隧道、运行中（已连接）、重连中（已启用且处于首次连接或重试中）、已停用。
- **页签筛选**：全部 / 运行中 / 重连中 / 已停用，每个页签都显示实时数量；四个页签等宽。
- **搜索**：对名称、`user@host:port`、SSH 主机/端口、监听与目标地址/端口、类型、认证方式、状态的中英文文字做不区分大小写匹配；以空格分隔的多个关键词需同时出现。
- **排序**：下拉框支持按名称（不区分大小写）、按状态（已连接 → 重连中 → 连接中 → 已停用）、按类型（远程 → 本地 → 动态）、按添加时间（新 → 旧）。
- **隧道卡片**：每行有
  - 复选框；
  - 名称、`user@host:port`、转发路由（`监听 → 目标`，动态代理为 `SOCKS5 · 地址`）；
  - 类型徽章（远程转发 / 本地转发 / 动态代理）和认证来源（自动 / Agent / 私钥 / 密码）；
  - 状态徽章：已连接（绿）、连接中（蓝）、重连中（黄，带尝试次数）、已停用（灰）；悬停显示完整状态或最近错误；
  - 启停 `Switch`、编辑 `ToolButton`、更多菜单 `ToolButton`。
- **行操作**：启停开关立即生效；编辑按钮或双击行进入编辑对话框；「更多」或右键菜单提供编辑隧道、立即重连（停用时不可用）、删除隧道。右键菜单在鼠标位置弹出。
- **批量操作**：勾选任意多行后显示批量栏：启用、停用、立即重连、删除、取消选择。`Delete` 键在搜索框未聚焦且没有对话框打开时触发批量删除确认。确认框显示目标名称，并警告删除会清除系统凭据库中的密码/口令。
- **空状态**：没有隧道时显示「还没有隧道」、说明与「添加隧道」按钮；筛选无匹配时显示「没有匹配的隧道」与「清除筛选」。
- **空状态之外的状态**：顶部「重连全部」只重连已启用的隧道；没有启用隧道时显示信息通知。
- **活动日志条**：收起时显示最新一条；展开后显示最近 7 条（时间、级别色点、消息），高度随日志数量变化。
- **刷新**：`QmlBridge` 的 350 ms 定时器读取 `AppService.list_tunnels()`、`statuses()` 和日志，只有隧道/状态签名或日志签名变化时才更新 QML 属性；网络与 SSH 始终在后台引擎线程。

### 新建 / 编辑隧道对话框

模态 `Dialog` 使用 FluentWinUI3 的标题、圆角背景、阴影、遮罩和底部按钮；表单放在可滚动的 `ScrollView` 中。

| 分组 | 字段 | 说明 |
| --- | --- | --- |
| 基本信息 | 隧道名称、转发类型 | 名称最多 60 个字符。类型为远程转发 `-R` / 本地转发 `-L` / 动态代理 `-D`，切换时字段说明、可见字段和路径预览同步更新 |
| SSH 服务器 | 主机 / ssh_config 别名、端口、用户名 | 可任意输入；当前已有隧道使用过服务器时显示「从已有主机中选择…」下拉框，选中后填入主机。端口留空使用 22 或 ssh_config 的 Port；用户名留空使用当前用户或 ssh_config 的 User |
| 转发设置 | 监听地址、监听端口、目标地址、目标端口 | 远程转发填服务端监听地址与本机/内网目标；本地转发监听地址固定 `127.0.0.1`，目标从服务端视角可达；动态代理只填监听地址和端口，目标字段隐藏。远程监听地址为 `0.0.0.0`、`*`、`::` 时显示 `GatewayPorts` 橙色提示。下方强调色预览条实时显示转发路径或 SOCKS5 地址 |
| 认证 | 自动 / Agent / 私钥 / 密码 | 自动读取 ssh_config 并尝试 agent 与默认密钥；Agent 使用运行中的 ssh-agent；私钥使用指定文件并可填口令；密码仅使用密码与 keyboard-interactive 密码回退。密码和口令均为掩码输入 |
| 高级设置 | SSH 配置文件、跳板机、主机密钥校验、known_hosts 文件、保活间隔、启用开关 | 默认折叠；编辑已有隧道且配置了 SSH 配置、跳板机、known_hosts 文件或非严格主机密钥策略时自动展开。选择「不校验」显示中间人风险警告；仅「严格校验」显示 known_hosts 文件 |

- **字段校验**：名称、SSH 主机/端口/用户名、监听/目标地址与端口、私钥文件、密码、口令、SSH 配置、跳板机、known_hosts 文件、保活间隔都有字段级错误行。`check_tunnel_input` 与桥接层先给出本地校验；`AppService.save_tunnel()` 的 `DuplicateNameError`、`KeyringUnavailableError`、服务层 `ValueError` 也会映射回字段。
- **定位错误**：提交失败时自动展开包含错误的高级分组，滚动到第一个错误字段并聚焦它；校验失败不写库。
- **编辑保留凭据**：密码或口令输入框留空表示保留系统凭据库中的原值，占位文字会提示「已保存在系统凭据库，留空则保持不变」；填写新值会覆盖。切换认证方式时旧方式的凭据被丢弃（由 `AppService` 合并规则处理）。
- **文件选择**：「选择…」按钮打开 Qt Quick Dialogs 的 `FileDialog`，选择私钥、SSH 配置或 known_hosts 文件。
- **默认值**：新建默认为远程转发、SSH 主机为空、端口为空（22/ssh_config）、监听 `127.0.0.1:8080`、目标 `127.0.0.1:8000`、自动认证、严格校验、保活 15 秒、保存后立即启用。切换类型时缺失的地址或端口会补默认值。
- **保存后行为**：新建成功会切回「全部」并清空搜索；编辑成功保持当前筛选。两者都会弹出成功通知，列表由轮询刷新。

## 活动日志页

- 级别筛选：全部 / 信息（含调试）/ 警告 / 错误（含严重）；搜索框只对日志消息做不区分大小写的子串匹配。
- 列表列：时间（完整 `YYYY-MM-DD HH:MM:SS`）、级别（彩色徽章）、消息（单行省略，悬停显示完整内容）。
- 最新日志在上方。开启「自动滚动」时新日志会滚回顶部；用户向下滚动会关闭自动滚动并显示「回到最新」按钮，点击可重新开启并回到最新。
- 「复制全部」按 `时间  [级别]  消息` 复制当前筛选结果到剪贴板；「清空显示」清空内存环形缓冲（不清除日志文件）。
- 空列表显示「没有符合条件的日志。」。

## 设置页

| 分组 | 项目 | 说明 |
| --- | --- | --- |
| 重连策略 | 初始重连间隔、最大重连间隔、退避倍数、随机抖动、稳定判定时间 | FluentWinUI3 `DoubleSpinBox`，范围分别 0.1–600、0.1–3600、1–10、0–0.9、0–3600；示例行实时计算连续失败时的等待序列与抖动百分比。最大间隔小于初始间隔时显示红色错误并拒绝保存 |
| 外观 | 主题模式、强调色 | `RadioButton` 选择浅色/深色并即时预览；强调色提供 8 个预设色块及 `#RRGGBB` 输入，输入实时校验。未保存的外观预览在离开设置页时还原；再次进入时表单从已保存设置重新加载。保存后写入 `settings.json` 并立即应用到整个界面 |
| 后台行为 | 开机自动启动、关闭窗口时最小化到系统托盘 | 保存时生效。开机自启动写当前用户的 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\sshtm`；取消勾选并保存会移除该项。关闭到托盘仅在系统托盘可用时生效，否则设置页会显示警告且关闭窗口仍退出 |
| 已信任的主机密钥 | 主机、算法、指纹、移除按钮 | 列出 `known_hosts.json` 中的记录；移除后刷新列表，下次连接重新进行主机密钥校验 |
| 数据位置与凭据 | 数据库路径、日志目录、系统凭据库服务名 | 只读展示：数据库、日志目录、`Windows 凭据管理器 · 服务名 sshtm.gui` |

- 「恢复默认」把当前表单恢复为默认值，并立即预览默认浅色主题与 `#5E6AD2` 强调色；之后仍需点击「保存设置」才会持久化。恢复默认会给出信息通知。
- 保存时桥接层先校验并调用 `AppService.save_settings()`，服务层再次验证、写盘把退避策略应用到引擎。校验失败不会写入，并保留表单。开机自启动写入失败不会让设置保存失败，但会额外弹出黄色警告。

## 系统托盘

- 打开「关闭窗口时最小化到系统托盘」并保存后，托盘图标才显示；关闭窗口会隐藏界面、保持隧道在线，首次隐藏弹出气泡提示。
- 默认关闭该选项：关闭窗口即停止引擎、关闭全部转发并退出。
- 托盘由 Python 的 `QSystemTrayIcon` + `QMenu` 管理；菜单项：打开 sshtm、停用/启用全部隧道、立即重连全部、退出。双击或单击托盘图标恢复窗口。
- 托盘提示实时显示 `在线数/已启用数 条隧道在线`；没有隧道时为「sshtm · 尚未添加隧道」。
- 在没有系统托盘的会话中，关闭到托盘不会生效，设置页显示黄色提示。

## 关于对话框

侧栏底部「关于 sshtm」打开 FluentWinUI3 `Dialog`，显示版本号、功能简介、凭据只保存在系统凭据库的说明和界面所用 Qt Quick Controls FluentWinUI3 风格。版本号来自 `sshtm.__version__`。

## 截图索引（docs/screenshots）

以下截图均为 0.1.0 真实窗口截图，使用真实 QML 应用、本地临时 asyncssh 测试服务端、假 keyring 与临时数据目录；采集时窗口置顶，以系统屏幕捕获包含 Windows 原生标题栏的整个窗口，然后删除演示数据。它们不代表真实服务器或用户数据。

| 文件 | 内容 |
| --- | --- |
| `tunnels-light.png` / `tunnels-dark.png` | 隧道页（浅色 / 深色），包含已连接、重连中、连接中、已停用四种状态 |
| `tunnels-light-selected.png` | 选中两条隧道后的批量操作栏 |
| `tunnels-empty.png` | 空状态引导 |
| `activity-light.png` | 活动日志条展开 |
| `dialog-add.png` / `dialog-add-bottom.png` | 新建对话框顶部与滚动到底部后的区域 |
| `dialog-auth-password.png` / `dialog-auth-key.png` / `dialog-dynamic.png` | 密码认证、私钥认证、动态代理类型 |
| `dialog-edit-advanced.png` / `dialog-validation.png` | 编辑对话框的高级设置；字段校验与自动定位 |
| `logs-light.png` / `logs-dark.png` | 活动日志页（浅色 / 深色） |
| `settings-light.png` / `settings-dark.png` | 设置页（浅色 / 深色） |
| `about.png` | 关于对话框 |

## 凭据与安全

- 桌面版密码与私钥口令只通过 `keyring` 写入当前 Windows 用户的凭据管理器（目标名 `sshtm.gui`，用户名是隧道 UUID，内容是 `{"password": ...}` 或 `{"passphrase": ...}`）。
- 系统凭据库不可用时，保存密码或口令会失败并提示，不会退回明文存储。
- 保存顺序是先写凭据库，再写 SQLite；SQLite 写入失败时回滚凭据库。删除隧道时删除数据库记录后再清除凭据；切换认证方式丢弃旧方式凭据。
- 已保存的密码/口令不会回填到 QML；编辑对话框只接收 `has_password` / `has_passphrase` 布尔标记和空输入框。用户新输入经桥接层交给 `AppService` 合并，不写入数据库、设置文件或日志。
- 桌面版默认严格校验主机密钥；`accept-new` 只在认证成功后记录指纹，指纹变化会拒绝且不覆盖；`insecure` 仅用于隔离测试环境。
- 桌面版的 `auto` 认证会读取 `ssh_config`、agent 与 `~/.ssh` 默认密钥；桥接层不会记录或回传凭据内容。

## 引擎行为

- `Engine` 在名为 `sshtm-engine` 的后台线程中运行独立 asyncio 事件循环；每 0.6 秒或被唤醒时，把 SQLite 中的隧道列表与内存记录对账：
  - 新增且启用的隧道 → 创建 `ServerSupervisor` 并连接；
  - 配置变化或重新启用的隧道 → 停止旧监督器并按新配置重新连接；
  - 停用或删除的隧道 → 停止监督器、关闭监听与连接；
  - 连接失败或断开 → 由 `ServerSupervisor` 按退避策略重试，并写入状态与活动日志；
  - 引擎停止 → 并发停止所有监督器并释放转发。
- 桌面引擎每条隧道使用独立 SSH 连接；`sshtm` 桌面版的状态由引擎线程写入带锁字典，`QmlBridge` 在 GUI 线程读取。
- 手动重连（行菜单、批量栏、顶部「重连全部」、托盘）调用 `ServerSupervisor.request_reconnect()` 并重置退避/日志状态；桥接层只重连已启用的隧道。
- 保存设置时新的退避参数写入 `settings.json` 并立即应用到引擎。

## 测试

- `tests/test_gui_store.py`：输入校验、SQLite 读写与迁移、不含秘密、设置持久化/校验、凭据合并（假 keyring）。
- `tests/test_gui_engine.py`：真实 asyncssh 服务端的 remote / local / dynamic 转发、启停、编辑重连、删除清凭据、认证失败重试、严格校验、首次信任与遗忘、断线重连、手动重连、设置生效。
- `tests/test_gui_qml.py`：离屏 Qt（软件场景图）中加载真实 `Main.qml` 与全部 QML 页面，并驱动真实 `QmlBridge` / `AppService` / `Engine`。覆盖窗口与原生控件、侧栏导航、类型/认证页签、文本输入信号、已有主机建议、新建与编辑保留密码、重复名称与缺密码错误、高级设置、校验失败滚动、批量启停、删除确认、活动条、筛选/搜索/排序、日志筛选/复制/清空、设置保存与校验、自启动回调、主题预览与取消、强调色校验、信任主机移除、重连过滤、依赖与字体约束。全部使用假 keyring 和临时数据目录。

运行方式见 [README](../README.md#开发与测试)。QML 测试模块在导入 PySide6 之前固定 `QT_QPA_PLATFORM=offscreen`、软件场景图和 `FluentWinUI3`，不会抢占真实窗口焦点。离屏平台可能出现 `QFontDatabase: Cannot find font directory` 这类 Qt 离屏插件提示，不影响断言。

## 已知限制与排障

- **窗口不出现**：确认处于交互式桌面会话；用 `--log-level debug` 并查看 `%LOCALAPPDATA%\sshtm\logs\sshtm-gui.log`。QML 加载失败或 QML 警告会以 `QML:` 前缀写入该日志。
- **界面看起来不是 FluentWinUI3**：检查是否通过 `start.bat` / `sshtm gui` 启动；桌面入口必须在创建 `QApplication` 前设置 `QT_QUICK_CONTROLS_STYLE=FluentWinUI3` 并调用 `QQuickStyle.setStyle("FluentWinUI3")`。
- **字体与控件样式不一致**：文字字体族不应由应用指定。若出现自定义字族，检查新增 QML 是否写入 `font.family`；只有承载图标的 `iconFont` 允许使用。字号和字重可以用于层级。
- **深色主题对比度问题**：所有 QML 文字/背景应使用 `ui.*` 语义色；避免硬编码浅色底或黑色文字。
- **保存密码失败**：确认当前用户能打开 Windows 凭据管理器；服务会话或受限远程会话可能不可用。
- **Agent 认证失败**：桌面版需要有效的 `SSH_AUTH_SOCK`；Windows 原生 OpenSSH agent 命名管道未在桌面版适配，可改用私钥文件或自动模式。
- **严格校验失败**：核对 ssh_config 别名解析后的真实主机与端口和 known_hosts 条目；可在高级设置指定 known_hosts 文件或改用首次信任。
- **远程转发连上但端口不可用**：检查服务端 `AllowTcpForwarding`、`GatewayPorts` 与防火墙。
- **托盘图标不出现**：只有保存关闭到托盘设置且系统托盘可用时才会显示；在没有托盘的会话中关闭窗口会退出。
- **高 DPI**：应用使用 `HighDpiScaleFactorRoundingPolicy.PassThrough`；系统缩放 125%/150% 时可读性由 Qt 和控件风格处理，最小逻辑尺寸仍为 1080×700。
- **打包**：`scripts/sshtm-gui.spec` 当前未完成实际构建验证。桌面版仅在 Windows 10、Python 3.15.3、PySide6 6.12.1 上实测，其他平台与 Qt 版本需要重新验证。
