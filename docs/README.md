# sshtm 文档

> 仓库规则：先完成全部操作，再提交并推送到 `origin/main`；每次修改都必须提交并推送。面向用户和仓库访客的说明必须使用中文（`AGENTS.md` 这类代理内部记录不受此限）。

本目录是 sshtm 的正式文档集。建议按下面的顺序阅读：

| 文档 | 内容 |
| --- | --- |
| [README.md](../README.md) | 项目总览、功能、安装、启动、安全模型、数据目录和测试入口 |
| [gui.md](gui.md) | 桌面版：界面、主题、对话框、托盘、设置、凭据、运行机制和排障 |
| [architecture.md](architecture.md) | 整体架构、进程与模块、桌面/CLI 数据流、状态机、接口与设计决策 |
| [configuration.md](configuration.md) | CLI 的 TOML 配置字段、凭据解析、ssh_config、跳板机和批量 JSON 清单 |
| [operations.md](operations.md) | CLI 日常操作、退出码、运行文件、常驻部署、排障和安全建议 |
| [AGENTS.md](../AGENTS.md) | 面向编码代理与贡献者的工程约定、架构不变量、测试与提交流程 |

## 示例与资源

- [sshtm.example.toml](../sshtm.example.toml)：可运行的示例配置，可复制为 `sshtm.toml` 或通过 `sshtm init` 生成。
- [docs/screenshots](screenshots/)：桌面版真实窗口截图（浅色、深色、对话框、日志、设置与关于）。
- 快捷启动入口：根目录 `start.bat`（桌面版）以及 [scripts/](../scripts/) 下的 Windows 批处理包装。

## 版本信息

- 当前版本：`0.1.0`
- 源码安装入口：`sshtm`（CLI）与 `sshtm-gui`（桌面版）
- 运行时与测试环境：Windows 10 x64、Python 3.15.3、PySide6-Essentials 6.12.1、asyncssh 2.25.0、keyring 25.7.0
