# AGENTS.md — 工程约定与协作指南

> **工作流规则（最高优先级）：先完成全部操作（代码、文档、验证，以及 GitHub 仓库描述等外部设置），再提交（`git commit`）并推送到 GitHub 的 `main` 分支（`origin/main`）。本仓库的每一次修改都必须实际提交并推送；只修改不提交、只提交不推送，均视为未完成。**
>
> **语言规则：面向用户和仓库访客的说明必须使用中文**，包括 GitHub 仓库描述、提交信息与说明、Release 说明、README、`docs/` 文档、界面与命令行文案、包元数据等。`AGENTS.md` 这类代理内部记录不受此限制，可以使用任意语言。
>
> 公开仓库：<https://github.com/xingchen-Forever/ssh-reverse-tunnel-manager>。提交只使用 GitHub noreply 邮箱身份；不得把真实姓名、私人邮箱、访问令牌、私钥或本机用户目录写进仓库。

本文件约束在本仓库内进行的一切修改。开始工作前请同时阅读 [README.md](README.md)、[docs/architecture.md](docs/architecture.md) 和 [docs/gui.md](docs/gui.md)。

## 项目概览

`sshtm` 是 Python 编写的 SSH 常驻端口转发管理器，提供两个入口：

- **桌面应用（主入口）**：PySide6（Qt Quick）+ Qt Quick Controls 官方 `FluentWinUI3` 风格；支持 remote `-R` / local `-L` / dynamic SOCKS5 `-D`，断线自动重连，系统托盘，Windows 凭据库。
- **CLI 守护进程**：`sshtm` 命令与本地 HTTP JSON 控制接口，TOML 配置，按服务端共享 SSH 连接，支持离线改配置与在线 RPC 两种后端。

当前版本 `0.1.0`，仓库采用 `main` 单主干。发布到远端前必须用匿名 GitHub 提交身份。

## 环境与命令

- Python ≥ 3.11；在 Windows 上优先使用 `py -3` 或 `.venv\Scripts\python.exe`，因为 `python` 可能是应用商店占位别名。
- 运行时依赖：`asyncssh>=2.14,<3`、`bcrypt>=4,<6`、`tomlkit>=0.13,<1`、`PySide6-Essentials>=6.12,<7`、`keyring>=25,<26`。开发依赖：`pytest>=8`、`pytest-asyncio>=0.23`。可选：`gssapi`；打包工具 PyInstaller 不在运行时依赖中。
- 实测环境：Windows 10 x64、Python 3.15.3、PySide6-Essentials 6.12.1、asyncssh 2.25.0、keyring 25.7.0；完整列表见 [requirements.lock.txt](requirements.lock.txt)。
- 安装：`py -3 -m venv .venv`，然后 `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"`。构建后端需要 `setuptools`；离线时可加 `--no-build-isolation`。若网络受限，可给 pip 传入可用的本地代理。
- 启动：根目录 `start.bat`（无窗口，推荐本地使用）或 `sshtm gui` / `sshtm-gui` / `.\.venv\Scripts\python.exe -m sshtm.gui [--data-dir DIR]`。CLI 的批处理包装在 `scripts\`，与根目录桌面启动脚本不同。
- 编辑含中文的源文件时必须用 UTF-8，并用支持 UTF-8 的编辑工具；不要用 PowerShell 5.1 的 `Get-Content -Raw | Set-Content` 处理中文源码。
- 编辑前先读对应文件；改完后运行相关测试；不得提交 `.venv/`、`__pycache__/`、`.pytest_cache/`、构建产物或本地用户数据。

### 测试命令

```powershell
# 全量
.\.venv\Scripts\python.exe -m pytest -q

# 桌面数据层与引擎
.\.venv\Scripts\python.exe -m pytest tests\test_gui_store.py tests\test_gui_engine.py -q

# 仅 QML 界面与桥接；模块自身固定 offscreen + software，不需要真实窗口
.\.venv\Scripts\python.exe -m pytest tests\test_gui_qml.py -q

# 示例配置自检（不启动守护进程）
.\.venv\Scripts\sshtm.exe check --config sshtm.example.toml
```

- GUI 测试进程内只创建一次 `QApplication` 与 `QQuickStyle`；不要并发运行多个加载 QML 的测试进程。QML 测试使用离屏平台，软件场景图下可能输出 `QFontDatabase: Cannot find font directory` 等 Qt 噪声。
- OpenSSH 集成测试找不到 `sshd` 时跳过；设置 `SSHTM_TEST_SSHD=<sshd.exe 绝对路径>` 后可执行。`SSHTM_TEST_SSH_PASSWORD` 控制真实 OpenSSH 密码认证用例。
- CLI/守护进程测试会在临时目录启动本地 asyncssh 服务端或独立 sshd，不修改系统 sshd 配置，也不访问真实凭据库/注册表。

## 目录结构

```text
src/sshtm/
  __init__.py        版本号
  __main__.py        python -m sshtm（CLI）
  store.py           桌面版：Tunnel/TunnelStore、parse_tunnel/check_tunnel_input、GuiSettings/SettingsStore、default_data_dir
  credentials.py     桌面版：keyring 封装、凭据合并/脱敏
  engine.py          桌面版：后台 asyncio 引擎，每条启用隧道一个 ServerSupervisor
  app.py             桌面版：AppService（保存、启停、删除、重连、设置、信任记录）
  viewmodel.py       展示纯函数：类型/认证/状态/错误标签、路由与状态视图
  gui/
    __main__.py      桌面入口：QQuickStyle("FluentWinUI3")、应用服务、QmlBridge、QQmlApplicationEngine
    bridge.py        QmlBridge：QML 属性 + 槽、350 ms 轮询、UiTheme、托盘/菜单、主题预览
    theme.py         UiTheme：colorScheme、QPalette.Accent、语义色；只保留图标字体
    icon.py          QPainter 生成程序图标
    autostart.py     HKCU Run 开机自启动
    qml/
      Main.qml              ApplicationWindow（原生标题栏）+ 侧栏 + StackLayout + 关于
      TunnelPage.qml        统计卡、TabBar 筛选、搜索、排序、卡片列表、批量栏、活动条
      TunnelDialog.qml      新建/编辑、TabBar 类型/认证、已有主机建议、FileDialog、校验定位、高级设置
      LogPage.qml           级别筛选、搜索、自动滚动、复制、清空
      SettingsPage.qml      重连策略、外观、后台行为、信任主机、数据位置
      components/           Card、Badge、AppIcon、StatCard、ToastHost
  cli.py             参数解析、命令分发、文本/JSON 输出、退出码；gui 转发到桌面入口
  backend.py         在线走 RPC、离线改配置的统一后端
  client.py          同步 RPC 客户端、守护进程发现、后台启动/停止、日志文件路径
  daemon.py          Daemon：HTTP 控制接口、op_* 操作、_mutate 事务
  runtime.py         ServerSupervisor / TunnelRuntime
  ssh.py             凭据解析、连接参数、ssh_config、ProxyJump、主机密钥策略、指纹、错误分类
  config.py          配置数据类、校验、TOML 解析、脱敏、路径
  storage.py         tomlkit 注释保留写回、原子写、示例配置
  mutations.py       纯函数配置变更、批量端口、端口表达式
  backoff.py         带抖动的指数退避
  logutil.py         日志配置、RingBufferHandler、日志文件读取
  errors.py          异常类型与退出码
tests/
  helpers.py         FakeSSHServer、echo 服务、端口与轮询辅助、tcp/socks5 往返
  test_gui_store.py  数据层与设置/凭据合并（假 keyring）
  test_gui_engine.py 真实 asyncssh 的桌面引擎行为
  test_gui_qml.py    离屏 QML 界面 + 真实 QmlBridge/AppService/Engine（假 keyring；含字体/依赖静态检查）
  test_config.py / test_mutations.py / test_ssh_helpers.py
  test_daemon_e2e.py / test_cli_e2e.py / test_openssh_integration.py
docs/
  README.md  gui.md  architecture.md  configuration.md  operations.md  screenshots/
scripts/             CLI 的 Windows 批处理包装、可选 PyInstaller spec
start.bat            桌面版快速启动脚本（纯 ASCII + CRLF）
sshtm.example.toml   CLI 示例配置
```

## 架构不变量

### CLI 守护进程

1. **依赖方向**：`errors` / `config` / `backoff` ← `storage` / `mutations` / `ssh` ← `runtime` ← `daemon`；`client` ← `backend` ← `cli`。底层模块不得导入 `daemon` 或 `cli`。
2. **一个服务端至多一条活动 SSH 连接**，同一服务端的启用隧道共享；在线新增或重建单条隧道不得重建 SSH 连接。
3. **连接级与隧道级退避分离**：隧道建立失败（如远端端口被占用）只重试该隧道，不影响同连接其他隧道，也不重连 SSH。
4. **写事务顺序**：复制候选配置 → 变更与校验 → 原子写盘 → 替换内存配置 → 应用运行时。任何一步失败不得留下部分修改。读操作不取写锁。
5. **在线/离线共用 `mutations`**：新增配置操作时两边行为必须一致；CLI 只经 `Backend` 操作。
6. **敏感信息不落日志/状态/错误消息**：`password`、`passphrase`、`pkcs11_pin` 只进入 `ssh.py` 的连接参数；`ServerConfig.__repr__` 屏蔽、`Config.to_public_dict()` 脱敏、`classify_error()` 不拼接原始凭据文本。
7. **主机密钥策略**：`strict` 默认；`accept-new` 只在认证成功后记录指纹，后续指纹变化必须拒绝且不覆盖；`insecure` 必须显式选择。CLI 与桌面版各自由状态目录的 `known_hosts.json` 记录。
8. **`ssh_config=[]` 表示禁用配置**，通过空文件交给 asyncssh（`[]` 会被 asyncssh 当作默认配置）。`ServerConfig.port/user` 缺省 `None`，只有显式值才覆盖 ssh_config。
9. **Windows 兼容**：只用 asyncio 流/TCP，不使用 Unix 域套接字；控制接口响应写完要关闭连接并等待关闭完成。

### 桌面应用

10. **使用 Qt 官方 FluentWinUI3 风格与原生标题栏**：控件来自 Qt Quick Controls `FluentWinUI3`（按钮、输入框、下拉框、开关、复选框、单选按钮、TabBar、DoubleSpinBox、ItemDelegate、Menu、Dialog、ScrollView、ScrollBar、ToolTip、FileDialog）。启动必须在创建首个 `QApplication` 之前设置 `QT_QUICK_CONTROLS_STYLE=FluentWinUI3` 并调用 `QQuickStyle.setStyle("FluentWinUI3")`。禁止引入第三方 Fluent 控件库，禁止自绘按钮/开关/输入框/页签/对话框，不使用无边框自绘标题栏。允许的例外：应用外壳与卡片底板（侧栏 `Rectangle`、`components/Card.qml`）、状态/类型徽章 `Badge`、`StatCard`、强调色色块、通知条 `ToastHost`，以及承载图标的 Windows 图标字体。
11. **只使用系统默认文字字体**：不要调用 `app.setFont()`；不要在 QML 中为文字指定 `font.family`（包括 Consolas 等“等宽字体”）。`font.family` 只允许用于图标字形（`ui.iconFont`，优先 Segoe Fluent Icons，回退 Segoe MDL2 Assets）。字号与字重可以用于层级。新增静态检查须继续保证这一点。
12. **主题**：`QGuiApplication.styleHints().setColorScheme()` 负责明暗，`QPalette.Accent/Highlight/Link/HighlightedText` 负责强调色；`UiTheme` 提供 QML 语义色（canvas/sidebar/surface/border/text/success/warning/danger/info 等）。所有外壳、文字和背景必须使用 `ui.*`，禁止硬编码浅色底或黑白字。修改主题/强调色后同时更新系统调色板与 `ui`，并 emit `changed`。深色原生标题栏由 Qt 处理。
13. **QML 绑定与状态更新**：
    - 不要用命令式赋值覆盖带绑定的属性（例如在函数中写 `typeTabs.currentIndex = ...`），否则绑定被移除，之后切换表单不再同步。页签/策略下拉的 `currentIndex` 由 `dialog.form.*` 绑定驱动；只在 `onCurrentIndexChanged` / `onActivated` 中回写 `form`。
    - `form` / `draft` 是 JavaScript 对象；修改单个字段要用 `Object.assign({}, form)` 整体替换才能触发通知。直接修改嵌套属性不会通知界面。
    - 等宽页签的按钮 `width` 绑定到 `TabBar.width` 时，必须给 `TabBar` 显式设 `implicitWidth: 0` 并让布局的 `Layout.fillWidth` 决定实际宽度，否则与 `TabBar` 的 `implicitWidth` 形成绑定循环。
    - 不要声明会遮蔽 `Text` 内置属性的自定义属性（例如图标组件用 `iconColor`，不要用 `color`）。QML `Text` 没有 `selectByMouse`；需要可选文本时用 `TextEdit`。
    - `Dialog` / `Popup` 有进入/退出动画。测试必须用 `wait_until` 等 `opened`、`contentY` 等状态，不写固定长 sleep。
14. **QML 与 Python 边界**：`QmlBridge` 槽接收 dict/list，返回给 QML 的值转成 JS 对象/数组；回读 QML 的 `var` 属性在测试中要用 `.toVariant()`。QML 侧不直接访问数据库、keyring 或引擎线程；校验、凭据合并、SQLite 写入都通过 `AppService`。已保存的密码/口令不会返回 QML，也不会写入日志。
15. **退出顺序**：QML 绑定引用上下文属性 `backend` 和 `ui`。退出时先清空窗口引用并调用 `bridge.detachWindow()`，再销毁 QML 引擎（`deleteLater()` + `sendPostedEvents(DeferredDelete)`），然后 `bridge.shutdown()`，最后 `engine.stop()`。测试 fixture 必须保持相同顺序，否则会刷出 `Cannot read property ... of null` 的退出警告。
16. **GUI 线程不阻塞**：所有 SSH 操作在 `Engine` 后台线程；GUI 线程只做 SQLite/keyring 短操作和 QML 数据准备。`QmlBridge` 每 350 ms 轮询 `list_tunnels()`、`statuses()`、日志与信任列表，按签名变化 emit 属性。禁止在 GUI/QML 线程 `await` 或调用 asyncio。
17. **桌面引擎模型**：每条启用的隧道一个 `ServerSupervisor`（一条 SSH 连接承载一条隧道）；`_records` 仅包含已启用隧道；监督器尚未首次调度时状态报告 `connecting`。手动重连和设置变更先把状态置为 `connecting`，再请求重连，避免轮询误报「已停用」。`Engine.start()` 之前修改的设置先保存，线程启动时生效。
18. **凭据只进系统凭据库**：桌面 `password` / `passphrase` 只通过 `keyring`（服务名 `sshtm.gui`，用户名是隧道 UUID）访问；`tunnels.sqlite3`、`settings.json`、日志与日志环不得出现秘密。`AppService.save_tunnel` 先写凭据再写库、库写入失败回滚凭据、切换认证方式丢弃旧凭据。`tests/test_gui_qml.py` 与 `test_gui_engine.py` 必须使用内存假 keyring，绝不触碰真实 Windows 凭据管理器；QML 测试同时桩掉 `autostart.apply_autostart`，不写注册表。
19. **数据目录**：桌面默认 `%LOCALAPPDATA%\sshtm`（`SSHTM_GUI_DATA_DIR` 可覆盖），包含 `tunnels.sqlite3`、`settings.json`、`known_hosts.json`、`logs/sshtm-gui.log`。CLI 状态默认也是该目录，但使用 `daemon.json`、`control.token`、`daemon.lock`、`logs/sshtm.log` 等；两者都会用 `known_hosts.json`。同时运行桌面版和 CLI 时，为 CLI 使用独立 `--state-dir`（文档必须保持这一说明）。`sshtm gui` 只是转发到 `sshtm.gui.__main__.main`。

## 开发流程与提交

1. 编辑前先读相关源码、测试、文档和本文件；不要猜测行为。
2. 实现后更新测试与文档。文档、代码与本文件不一致时，以实际可验证行为为准并同步修正。
3. 在任何交付前运行受影响的测试；本仓库的基线是：完整的 `tests/test_gui_qml.py`（23 项）和 `tests/test_gui_store.py`、`tests/test_gui_engine.py` 必须通过，全量基线包含 CLI/守护进程/OpenSSH 测试（无 `sshd` 时 6 个 OpenSSH 用例跳过）。
4. **先完成操作，再提交并推送**：完成本项操作的全部文件修改、文档更新、测试验证和外部设置（例如 GitHub 仓库描述），然后执行：
   ```powershell
   git add -A
   git commit -m "<类型>：<中文摘要>" -m "<中文详细说明>"
   git push origin main
   ```
   提交信息（主题与正文）必须使用中文，例如 `修复：保存设置后刷新托盘状态`。每次修改都必须形成提交并推送；不要在操作尚未完成时提前提交再补提交。提交前用 `git status --short` 确认没有未提交/未跟踪的杂项，`git diff --cached --check` 确认无明显格式问题。提交只使用 GitHub noreply 身份；不要泄露真实邮箱、私钥、token 或本机路径。不要改写已推送的历史（除非任务明确要求，并在执行前核对远端状态）。
5. 发布/清理类操作要用远端真实状态（`git ls-remote`、GitHub API 或 Web 界面）验证结果，不能只看本地。

## 编码约定

- 仅使用标准库及项目声明的依赖；新增运行依赖需写进 `pyproject.toml` 并说明用途。GUI 相关依赖放主依赖，开发/构建工具放可选依赖。
- 纯函数优先：校验、解析、退避、端口表达式、配置变更、展示标签等集中在无副作用的函数中。副作用集中在 `daemon.py` / `client.py` / `cli.py` / `engine.py` / `app.py` / `gui/bridge.py`。
- 面向用户的错误消息用中文；机器可读错误通过稳定的 `code` / `category` 暴露。CLI 退出码见 [docs/operations.md](docs/operations.md)。
- 注释解释“为什么”，不复述代码。公开文档、截图、示例和提交不得包含真实服务器、真实凭据或本机用户信息。
- 桌面版字段变更必须同步：`store.py` 的 `_COLUMNS` / `parse_tunnel` / `check_tunnel_input`（若涉及校验）、`gui/bridge.py` 的展示字段和错误映射、`gui/qml/TunnelDialog.qml` 的表单/校验、`gui/qml/TunnelPage.qml` 的展示、`tests/test_gui_store.py` 与 `tests/test_gui_qml.py`、`docs/gui.md`。
- CLI 的 `ServerConfig` 字段变更必须同步：`config.py` 的校验/序列化/脱敏、`ssh.py` 的连接参数、`cli.py` 的 `server add/update`、[docs/configuration.md](docs/configuration.md)、[sshtm.example.toml](sshtm.example.toml)、`tests/test_ssh_helpers.py`。
- CLI 的 `TunnelConfig` 字段变更必须同步：`config.py` 校验与序列化、`mutations.py`、`runtime.py` 的重建判定、`cli.py` 输出、[docs/configuration.md](docs/configuration.md)、相关测试。
- 新增 `op_*` 操作必须同步 `daemon.py`、`cli.py`（及 batch，如适用）、[docs/architecture.md](docs/architecture.md) 的控制接口列表和测试。
- 新增桌面页面/对话框必须更新 `docs/gui.md`、[README.md](README.md) 和相关截图；文档截图必须来自真实窗口（包含原生标题栏），不能使用合成的假界面。
- 截图/视觉验证等临时脚本放在 `.scratch/`（已 gitignore）；不要提交。`docs/screenshots/` 只保留最终截图。

## 测试与质量要求

- 修改纯函数要补/改单元测试；修改 `ssh.py`、`runtime.py`、`daemon.py`、`cli.py` 必须运行全量套件。
- 真实转发修复必须在 `test_daemon_e2e.py`、`test_gui_engine.py` 或 `test_openssh_integration.py` 中加入真实往返验证，不要只用 mock。测试辅助中的端口用 0/free port，等待用 `wait_until`。
- `tests/test_gui_qml.py` 在导入 Qt 之前固定 `QT_QPA_PLATFORM=offscreen`、`QT_QUICK_BACKEND=software`、`QT_QUICK_CONTROLS_STYLE=FluentWinUI3`。`qapp` fixture 整个进程只创建一次应用；`gui` fixture 使用真实 `TunnelStore/SettingsStore/Engine/AppService/QmlBridge` 与真实 `Main.qml`，用假 keyring 和假 autostart，按第 15 条的退出顺序清理。QML 的公开入口（如 `win.openAddTunnel()`、`navigate()`）用于测试，断言前用 `wait_until` 等界面状态稳定。
- 测试中禁止接触真实 Windows 凭据管理器、真实 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`、真实用户数据目录或本机 SSH 配置。测试不安装/卸载系统服务。
- CI 或本地跑完测试后，确认没有残留后台进程、临时数据、`__pycache__` 或 `.pytest_cache` 被加入提交。
- 静态约束由测试守护：当前应用文字不能有 `font.family`（除图标 `ui.iconFont`）、不能调用 `setFont`；QML 入口必须选择 `FluentWinUI3`。

## 已知限制与待办

- 桌面版只在 Windows 10 + Python 3.15.3 + PySide6 6.12.1 上实测；Linux/macOS 的桌面行为、托盘、标题栏和凭据库未验证。CLI 有非 Windows 路径分支，但需要在目标平台重新测试。
- `scripts/sshtm-gui.spec` 是可选 PyInstaller 配置，0.1.0 未在本机构建验证；发布打包产物前需要验证 QML 数据、Qt Quick 插件和 PySide6 依赖是否完整收集。`[project.optional-dependencies] build` 默认不安装。
- 桌面版每条启用隧道一条独立 SSH 连接；CLI 按服务端共享连接。两套入口操作不同配置（SQLite vs TOML）；默认共享状态目录，同时长期运行建议给 CLI 独立 `--state-dir`。
- 桌面版的 Agent 认证依赖 `SSH_AUTH_SOCK`；Windows 原生 OpenSSH agent 的命名管道未在桌面版适配。可改用私钥文件或 `auto` 认证。
- 不支持需要人工交互的纯 OTP/键盘交互认证；密码凭据可回退 keyboard-interactive 密码。GSSAPI 需要可选依赖 `gssapi`。
- `proxy_jump` 与 `proxy_command` 同时配置时行为按 asyncssh 处理（`proxy_command` 生效），不推荐同时使用。
- 守护进程运行中手工改配置文件不会热加载；使用 `sshtm restart`。CLI 写回保留注释，但会以内存配置为基准覆盖外部编辑。
- CLI 日志不自动轮转；桌面版日志为滚动文件。
- 桌面版当前没有代码签名；首次运行可能触发 Windows SmartScreen。仓库尚未选定 `LICENSE`，在添加前默认保留所有权利；公开分发前请选择许可证并确认 Qt/PySide6 等第三方许可。
- 当前版本号 `0.1.0`；如果未来升级版本，需要同步 `pyproject.toml`、`src/sshtm/__init__.py`、界面中显示的版本（运行时时自动读取）和任何写死版本的文档/示例。
