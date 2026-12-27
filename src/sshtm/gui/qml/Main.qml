import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"

// Main shell. The window title bar is the native Windows title bar from
// ApplicationWindow (FluentWinUI3 style); inside it a NavigationView-like rail and a
// StackLayout of pages use stock WinUI3 controls, and the system tray is owned by
// QmlBridge (QSystemTrayIcon) so tunnels keep running when the window is hidden.
ApplicationWindow {
    id: win
    objectName: "mainWindow"

    width: 1280
    height: 860
    minimumWidth: 1080
    minimumHeight: 700
    visible: true
    title: backend.appTitle
    color: ui.canvas

    property int currentPage: 0
    readonly property int sidebarWidth: 232

    function showToast(kind, title, content) {
        toastHost.push(kind, title, content)
    }

    function engineTone(tone) {
        if (tone === "success") return ui.success
        if (tone === "warning") return ui.warning
        return ui.textTertiary
    }

    function navigate(index) {
        if (index === win.currentPage) {
            if (index === 1) logsPage.ensureNewest()
            return
        }
        if (win.currentPage === 2) settingsPage.onHidden()
        win.currentPage = index
        if (index === 1) logsPage.ensureNewest()
        else if (index === 2) settingsPage.onShown()
    }

    // Small entry points for automation tests and scripts; normal interaction goes
    // through the sidebar, page buttons and dialogs.
    function openAddTunnel() {
        navigate(0)
        tunnelsPage.addTunnel()
    }

    function openAbout() {
        aboutDialog.open()
    }

    onClosing: function(close) {
        if (backend.closeToTray && backend.trayAvailable) {
            close.accepted = false
            win.visible = false
            backend.showTrayHint()
        } else {
            close.accepted = true
            backend.quitApp()
        }
    }

    Item {
        id: contentRoot
        anchors.fill: parent

        RowLayout {
            anchors.fill: parent
            spacing: 0

            // ------------------------------------------------------------- navigation rail
            Rectangle {
                Layout.preferredWidth: win.sidebarWidth
                Layout.fillHeight: true
                color: ui.sidebar

                Rectangle {
                    anchors.right: parent.right
                    width: 1
                    height: parent.height
                    color: ui.border
                }

                ColumnLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    anchors.topMargin: 18
                    anchors.bottomMargin: 14
                    spacing: 4

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: 6
                        Layout.bottomMargin: 16
                        spacing: 11
                        Rectangle {
                            width: 36
                            height: 36
                            radius: 9
                            color: ui.accent
                            AppIcon {
                                anchors.centerIn: parent
                                glyph: "\uE8AB"
                                size: 18
                                iconColor: "#FFFFFF"
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: -1
                            Text { text: "sshtm"; color: ui.text; font.pixelSize: 19; font.weight: Font.DemiBold }
                            Text { text: "SSH 隧道管理"; color: ui.textTertiary; font.pixelSize: 11 }
                        }
                    }

                    ItemDelegate {
                        id: navTunnels
                        objectName: "navTunnels"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 42
                        highlighted: win.currentPage === 0
                        Accessible.name: "隧道"
                        onClicked: win.navigate(0)
                        contentItem: RowLayout {
                            spacing: 12
                            AppIcon {
                                glyph: "\uE8AB"
                                size: 16
                                iconColor: win.currentPage === 0 ? ui.accent : ui.textSecondary
                            }
                            Text {
                                Layout.fillWidth: true
                                text: "隧道"
                                color: ui.text
                                font.pixelSize: 14
                                font.weight: win.currentPage === 0 ? Font.DemiBold : Font.Normal
                                elide: Text.ElideRight
                            }
                            Text {
                                visible: backend.tunnels.length > 0
                                text: backend.tunnels.length
                                color: ui.textTertiary
                                font.pixelSize: 12
                            }
                        }
                    }

                    ItemDelegate {
                        id: navLogs
                        objectName: "navLogs"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 42
                        highlighted: win.currentPage === 1
                        Accessible.name: "活动日志"
                        onClicked: win.navigate(1)
                        contentItem: RowLayout {
                            spacing: 12
                            AppIcon {
                                glyph: "\uE81C"
                                size: 16
                                iconColor: win.currentPage === 1 ? ui.accent : ui.textSecondary
                            }
                            Text {
                                Layout.fillWidth: true
                                text: "活动日志"
                                color: ui.text
                                font.pixelSize: 14
                                font.weight: win.currentPage === 1 ? Font.DemiBold : Font.Normal
                            }
                        }
                    }

                    ItemDelegate {
                        id: navSettings
                        objectName: "navSettings"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 42
                        highlighted: win.currentPage === 2
                        Accessible.name: "设置"
                        onClicked: win.navigate(2)
                        contentItem: RowLayout {
                            spacing: 12
                            AppIcon {
                                glyph: "\uE713"
                                size: 16
                                iconColor: win.currentPage === 2 ? ui.accent : ui.textSecondary
                            }
                            Text {
                                Layout.fillWidth: true
                                text: "设置"
                                color: ui.text
                                font.pixelSize: 14
                                font.weight: win.currentPage === 2 ? Font.DemiBold : Font.Normal
                            }
                        }
                    }

                    Item { Layout.fillHeight: true }

                    Card {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 92
                        padding: 13

                        ColumnLayout {
                            anchors.fill: parent
                            spacing: 3
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 7
                                Rectangle {
                                    width: 8
                                    height: 8
                                    radius: 4
                                    color: win.engineTone(backend.engine.tone || "neutral")
                                    Layout.alignment: Qt.AlignVCenter
                                }
                                Text { text: "引擎状态"; color: ui.textSecondary; font.pixelSize: 11; font.weight: Font.Medium }
                                Item { Layout.fillWidth: true }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: backend.engine.title || ""
                                color: ui.text
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                            }
                            Text {
                                Layout.fillWidth: true
                                text: backend.engine.detail || ""
                                color: ui.textSecondary
                                font.pixelSize: 11
                                elide: Text.ElideRight
                            }
                        }
                    }

                    ItemDelegate {
                        id: aboutNav
                        objectName: "aboutNav"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 38
                        Layout.topMargin: 2
                        Accessible.name: "关于 sshtm"
                        onClicked: aboutDialog.open()
                        contentItem: RowLayout {
                            spacing: 12
                            AppIcon { glyph: "\uE946"; size: 15; iconColor: ui.textSecondary }
                            Text {
                                Layout.fillWidth: true
                                text: "关于 sshtm"
                                color: ui.textSecondary
                                font.pixelSize: 13
                            }
                            Text { text: "v" + backend.version; color: ui.textTertiary; font.pixelSize: 11 }
                        }
                    }
                }
            }

            // ------------------------------------------------------------- pages
            StackLayout {
                id: pageStack
                Layout.fillWidth: true
                Layout.fillHeight: true
                currentIndex: win.currentPage

                TunnelPage {
                    id: tunnelsPage
                    objectName: "tunnelPage"
                    onNotify: function(kind, title, content) { win.showToast(kind, title, content) }
                }
                LogPage {
                    id: logsPage
                    objectName: "logPage"
                    onNotify: function(kind, title, content) { win.showToast(kind, title, content) }
                }
                SettingsPage {
                    id: settingsPage
                    objectName: "settingsPage"
                    onNotify: function(kind, title, content) { win.showToast(kind, title, content) }
                }
            }
        }

        ToastHost {
            id: toastHost
            objectName: "toastHost"
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.topMargin: 16
            anchors.rightMargin: 20
            z: 50
        }
    }

    Connections {
        target: backend
        function onToast(kind, title, content) {
            win.showToast(kind, title, content)
        }
    }

    // ---------------------------------------------------------------- about dialog
    Dialog {
        id: aboutDialog
        objectName: "aboutDialog"
        title: "关于 sshtm"
        modal: true
        width: 540
        parent: Overlay.overlay
        x: Math.round((parent.width - width) / 2)
        y: Math.round((parent.height - height) / 2)
        closePolicy: Popup.CloseOnEscape

        contentItem: Item {
            implicitWidth: 492
            implicitHeight: 282

            ColumnLayout {
                anchors.fill: parent
                spacing: 14

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 14
                    Rectangle {
                        width: 52
                        height: 52
                        radius: 13
                        color: ui.accent
                        AppIcon {
                            anchors.centerIn: parent
                            glyph: "\uE8AB"
                            size: 26
                            iconColor: "#FFFFFF"
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Text {
                            text: "sshtm " + backend.version + " · SSH 常驻隧道管理器"
                            color: ui.text
                            font.pixelSize: 18
                            font.weight: Font.DemiBold
                            wrapMode: Text.Wrap
                        }
                        Text {
                            text: "断线自动重连的 SSH 端口转发管理工具"
                            color: ui.textSecondary
                            font.pixelSize: 13
                        }
                    }
                }

                Text {
                    Layout.fillWidth: true
                    text: "支持远程转发（-R）、本地转发（-L）与 SOCKS5 动态代理（-D）。隧道在后台运行，连接断开后按指数退避自动重试；关闭到托盘后转发保持在线。"
                    color: ui.text
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                    lineHeight: 1.25
                }
                Text {
                    Layout.fillWidth: true
                    text: "SSH 密码与私钥口令仅保存在当前 Windows 用户的系统凭据库（Windows 凭据管理器）中，不会写入数据库或日志。"
                    color: ui.textSecondary
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                    lineHeight: 1.25
                }
                Text {
                    Layout.fillWidth: true
                    text: "界面基于 Qt 6 自带的 Qt Quick Controls · FluentWinUI3 风格构建。"
                    color: ui.textTertiary
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                }
            }
        }

        footer: Item {
            implicitHeight: 64
            Rectangle {
                anchors.top: parent.top
                width: parent.width
                height: 1
                color: ui.divider
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 24
                anchors.rightMargin: 24
                spacing: 8
                Item { Layout.fillWidth: true }
                Button {
                    text: "知道了"
                    highlighted: true
                    onClicked: aboutDialog.close()
                }
            }
        }
    }
}
