import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"

// Settings page: WinUI3 NumberBox-like DoubleSpinBoxes, RadioButtons, native Switch,
// TextField, ToolButtons for accent swatches, and cards for trusted hosts + data paths.
Item {
    id: page
    objectName: "settingsPageRoot"

    property var draft: ({})
    property bool previewDirty: false
    property string accentError: ""
    property bool busy: false

    readonly property string rangeError: (draft.reconnect_max_delay !== undefined && draft.reconnect_min_delay !== undefined
                                          && Number(draft.reconnect_max_delay) < Number(draft.reconnect_min_delay))
                                         ? "最大重连间隔不能小于初始重连间隔。" : ""
    readonly property var accents: ["#5E6AD2", "#0067C0", "#0078D4", "#0F7B0F", "#C239B3", "#D83B01", "#B146C2", "#605E5C"]

    signal notify(string kind, string title, string content)

    Component.onCompleted: reloadSaved()

    function reloadSaved() {
        draft = Object.assign({}, backend.settings)
        accentError = ""
        previewDirty = false
    }

    function onShown() {
        reloadSaved()
    }

    function onHidden() {
        if (previewDirty) {
            backend.restoreSavedTheme()
            reloadSaved()
        }
    }

    function setField(key, value) {
        const next = Object.assign({}, draft)
        next[key] = value
        draft = next
    }

    function selectTheme(theme) {
        if (draft.theme === theme) return
        setField("theme", theme)
        updateThemePreview()
    }

    function selectAccent(color) {
        setField("accent", color)
        updateThemePreview()
    }

    function updateThemePreview() {
        const ok = backend.previewTheme(draft.theme || "light", draft.accent || "#5E6AD2")
        if (!ok) {
            accentError = "强调色必须是 #RRGGBB 格式。"
            return
        }
        accentError = ""
        previewDirty = true
    }

    function onAccentEdited(text) {
        setField("accent", text)
        updateThemePreview()
    }

    function normalizeAccentField() {
        const value = String(accentField.text || "").trim().toUpperCase()
        if (/^#[0-9A-F]{6}$/.test(value)) {
            setField("accent", value)
            updateThemePreview()
        }
    }

    function fmt(number) {
        const rounded = Math.round(Number(number) * 100) / 100
        return String(rounded)
    }

    function backoffExample() {
        const min = Number(draft.reconnect_min_delay)
        const max = Number(draft.reconnect_max_delay)
        const factor = Number(draft.reconnect_factor)
        const jitter = Number(draft.reconnect_jitter)
        if (!isFinite(min) || !isFinite(max) || !isFinite(factor) || !isFinite(jitter)) return ""
        const waits = []
        let wait = min
        for (let i = 0; i < 5; i++) {
            waits.push(fmt(wait))
            wait = Math.min(max, wait * factor)
        }
        return "示例：连续失败时的等待时间依次为 " + waits.join(" → ") + " 秒（含 ±" + Math.round(jitter * 100) + "% 随机抖动）。"
    }

    function restoreDefaults() {
        draft = backend.defaultSettings()
        accentError = ""
        previewDirty = true
        const ok = backend.previewTheme(draft.theme, draft.accent)
        if (!ok) accentError = "强调色必须是 #RRGGBB 格式。"
        notify("info", "已恢复默认值", "点击“保存设置”后，新的默认值才会写入配置文件。")
    }

    function saveSettings() {
        if (busy) return
        if (rangeError.length > 0) {
            notify("warning", "无法保存设置", rangeError)
            return
        }
        if (accentError.length > 0) {
            notify("warning", "无法保存设置", accentError)
            return
        }
        busy = true
        const res = backend.saveSettings(draft)
        busy = false
        if (!res.ok) {
            notify("error", "无法保存设置", res.error || "请检查输入后重试。")
            return
        }
        draft = Object.assign({}, res.settings || draft)
        previewDirty = false
        accentError = ""
        notify("success", "设置已保存", "新的重连策略与外观已立即生效。")
        if (res.autostartError) {
            notify("warning", "开机自启动未生效", res.autostartError)
        }
    }

    function forgetHost(host) {
        const ok = backend.forgetHost(host)
        if (ok) notify("success", "已移除信任记录", "不再信任 " + host + "。下次连接将重新校验主机密钥。")
        else notify("error", "无法移除信任记录", "记录可能已被移除。")
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 28
        anchors.rightMargin: 28
        anchors.topMargin: 24
        anchors.bottomMargin: 20
        spacing: 14

        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4
                Text { text: "设置"; color: ui.text; font.pixelSize: 28; font.weight: Font.DemiBold }
                Text {
                    Layout.fillWidth: true
                    text: "调整自动重连策略、界面外观和后台行为。设置会立即应用并保存到当前用户的数据目录。"
                    color: ui.textSecondary
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                }
            }
            Button { objectName: "restoreDefaultsButton"; text: "恢复默认"; onClicked: page.restoreDefaults() }
            Button {
                objectName: "saveSettingsButton"
                text: "保存设置"
                highlighted: true
                enabled: !page.busy
                onClicked: page.saveSettings()
            }
        }

        ScrollView {
            id: scroll
            objectName: "settingsScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            ScrollBar.vertical.policy: ScrollBar.AsNeeded
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            ColumnLayout {
                width: scroll.availableWidth
                spacing: 14

                // ------------------------------------------------------------ reconnect policy
                Card {
                    Layout.fillWidth: true
                    Layout.preferredHeight: policyLayout.implicitHeight + 2 * padding
                    padding: 20

                    ColumnLayout {
                        id: policyLayout
                        anchors.fill: parent
                        spacing: 12

                        Text { text: "重连策略"; color: ui.text; font.pixelSize: 16; font.weight: Font.DemiBold }
                        Text {
                            Layout.fillWidth: true
                            text: "连接断开后按指数退避重试，直至重新连上。时间以秒为单位。"
                            color: ui.textSecondary
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "初始重连间隔"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "第一次失败后等待的时间（0.1–600 秒）。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            RowLayout {
                                spacing: 6
                                DoubleSpinBox {
                                    id: minSpin
                                    objectName: "minDelaySpin"
                                    from: 0.1
                                    to: 600
                                    decimals: 1
                                    stepSize: 0.5
                                    value: page.draft.reconnect_min_delay !== undefined ? page.draft.reconnect_min_delay : 1.0
                                    Layout.preferredWidth: 168
                                    onValueModified: {
                                        if (page.draft.reconnect_min_delay !== value) page.setField("reconnect_min_delay", value)
                                    }
                                }
                                Text { text: "秒"; color: ui.textSecondary; font.pixelSize: 12 }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "最大重连间隔"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "退避等待时间的上限（0.1–3600 秒），不能小于初始间隔。"
                                    color: page.rangeError.length > 0 ? ui.danger : ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            RowLayout {
                                spacing: 6
                                DoubleSpinBox {
                                    id: maxSpin
                                    objectName: "maxDelaySpin"
                                    from: 0.1
                                    to: 3600
                                    decimals: 1
                                    stepSize: 0.5
                                    value: page.draft.reconnect_max_delay !== undefined ? page.draft.reconnect_max_delay : 30.0
                                    Layout.preferredWidth: 168
                                    onValueModified: {
                                        if (page.draft.reconnect_max_delay !== value) page.setField("reconnect_max_delay", value)
                                    }
                                }
                                Text { text: "秒"; color: ui.textSecondary; font.pixelSize: 12 }
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            visible: page.rangeError.length > 0
                            text: page.rangeError
                            color: ui.danger
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "退避倍数"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "每次失败后等待时间乘以的倍数（1–10）。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            RowLayout {
                                spacing: 6
                                DoubleSpinBox {
                                    id: factorSpin
                                    objectName: "factorSpin"
                                    from: 1
                                    to: 10
                                    decimals: 2
                                    stepSize: 0.1
                                    value: page.draft.reconnect_factor !== undefined ? page.draft.reconnect_factor : 2.0
                                    Layout.preferredWidth: 168
                                    onValueModified: {
                                        if (page.draft.reconnect_factor !== value) page.setField("reconnect_factor", value)
                                    }
                                }
                                Text { text: "倍"; color: ui.textSecondary; font.pixelSize: 12 }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "随机抖动"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "在等待时间上叠加随机比例，避免大量隧道同时重连（0–0.9，即 0–90%）。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            RowLayout {
                                spacing: 6
                                DoubleSpinBox {
                                    id: jitterSpin
                                    objectName: "jitterSpin"
                                    from: 0
                                    to: 0.9
                                    decimals: 2
                                    stepSize: 0.05
                                    value: page.draft.reconnect_jitter !== undefined ? page.draft.reconnect_jitter : 0.2
                                    Layout.preferredWidth: 168
                                    onValueModified: {
                                        if (page.draft.reconnect_jitter !== value) page.setField("reconnect_jitter", value)
                                    }
                                }
                                Text { text: "比例"; color: ui.textSecondary; font.pixelSize: 12 }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "稳定判定时间"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "连接保持稳定超过该时间后重置退避计数（0–3600 秒，0 表示不等待）。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            RowLayout {
                                spacing: 6
                                DoubleSpinBox {
                                    id: stableSpin
                                    objectName: "stableSpin"
                                    from: 0
                                    to: 3600
                                    decimals: 1
                                    stepSize: 1.0
                                    value: page.draft.stable_after !== undefined ? page.draft.stable_after : 8.0
                                    Layout.preferredWidth: 168
                                    onValueModified: {
                                        if (page.draft.stable_after !== value) page.setField("stable_after", value)
                                    }
                                }
                                Text { text: "秒"; color: ui.textSecondary; font.pixelSize: 12 }
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: exampleText.implicitHeight + 20
                            radius: 4
                            color: ui.accentSoft
                            Text {
                                id: exampleText
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.leftMargin: 12
                                anchors.rightMargin: 12
                                text: page.backoffExample()
                                color: ui.text
                                font.pixelSize: 12
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                }

                // ------------------------------------------------------------ appearance
                Card {
                    Layout.fillWidth: true
                    Layout.preferredHeight: appearanceLayout.implicitHeight + 2 * padding
                    padding: 20

                    ColumnLayout {
                        id: appearanceLayout
                        anchors.fill: parent
                        spacing: 12

                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "外观"; color: ui.text; font.pixelSize: 16; font.weight: Font.DemiBold }
                            Item { Layout.fillWidth: true }
                            Text {
                                visible: page.previewDirty
                                text: "正在预览未保存的外观"
                                color: ui.warning
                                font.pixelSize: 12
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "主题模式"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "选择后立即预览；点击“保存设置”后写入配置文件。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            RowLayout {
                                spacing: 18
                                RadioButton {
                                    objectName: "lightRadio"
                                    text: "浅色"
                                    checked: page.draft.theme === "light"
                                    onClicked: page.selectTheme("light")
                                }
                                RadioButton {
                                    objectName: "darkRadio"
                                    text: "深色"
                                    checked: page.draft.theme === "dark"
                                    onClicked: page.selectTheme("dark")
                                }
                            }
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            Text { text: "强调色"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                            RowLayout {
                                spacing: 2
                                Repeater {
                                    model: page.accents
                                    delegate: ToolButton {
                                        id: swatch
                                        required property string modelData
                                        property bool selected: String(page.draft.accent || "").toUpperCase() === modelData.toUpperCase()

                                        implicitWidth: 36
                                        implicitHeight: 36
                                        flat: true
                                        padding: 0
                                        Accessible.name: "强调色 " + modelData
                                        ToolTip.visible: hovered
                                        ToolTip.delay: 450
                                        ToolTip.text: modelData
                                        contentItem: Item {
                                            implicitWidth: 24
                                            implicitHeight: 24
                                            Rectangle {
                                                anchors.centerIn: parent
                                                width: 24
                                                height: 24
                                                radius: 12
                                                color: swatch.modelData
                                                border.width: swatch.selected ? 2 : 1
                                                border.color: swatch.selected ? ui.text : ui.border
                                                AppIcon {
                                                    anchors.centerIn: parent
                                                    visible: swatch.selected
                                                    glyph: "\uE73E"
                                                    size: 11
                                                    iconColor: "#FFFFFF"
                                                }
                                            }
                                        }
                                        onClicked: page.selectAccent(modelData)
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 10
                                TextField {
                                    id: accentField
                                    objectName: "accentField"
                                    Layout.preferredWidth: 132
                                    text: page.draft.accent || ""
                                    maximumLength: 7
                                    placeholderText: "#RRGGBB"
                                    onTextEdited: page.onAccentEdited(text)
                                    onEditingFinished: page.normalizeAccentField()
                                    Accessible.name: "自定义强调色"
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: "也可以直接输入十六进制颜色，例如 #0067C0。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                visible: page.accentError.length > 0
                                text: page.accentError
                                color: ui.danger
                                font.pixelSize: 12
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                }

                // ------------------------------------------------------------ background behaviour
                Card {
                    Layout.fillWidth: true
                    Layout.preferredHeight: backgroundLayout.implicitHeight + 2 * padding
                    padding: 20

                    ColumnLayout {
                        id: backgroundLayout
                        anchors.fill: parent
                        spacing: 12

                        Text { text: "后台行为"; color: ui.text; font.pixelSize: 16; font.weight: Font.DemiBold }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "开机自动启动"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "登录 Windows 后自动启动 sshtm。写入当前用户的启动项，不需要管理员权限。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            Switch {
                                checked: !!page.draft.autostart
                                onToggled: {
                                    if (page.draft.autostart !== checked) page.setField("autostart", checked)
                                }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: "关闭窗口时最小化到系统托盘"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                                Text {
                                    Layout.fillWidth: true
                                    text: "开启后关闭窗口仅隐藏界面，隧道保持在线；请从托盘菜单退出。"
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: !backend.trayAvailable
                                    text: "当前系统没有可用的托盘图标，关闭窗口仍会退出程序。"
                                    color: ui.warning
                                    font.pixelSize: 12
                                    wrapMode: Text.Wrap
                                }
                            }
                            Switch {
                                checked: !!page.draft.close_to_tray
                                onToggled: {
                                    if (page.draft.close_to_tray !== checked) page.setField("close_to_tray", checked)
                                }
                            }
                        }
                    }
                }

                // ------------------------------------------------------------ trusted host keys
                Card {
                    Layout.fillWidth: true
                    Layout.preferredHeight: trustedLayout.implicitHeight + 2 * padding
                    padding: 20

                    ColumnLayout {
                        id: trustedLayout
                        anchors.fill: parent
                        spacing: 12

                        Text { text: "已信任的主机密钥"; color: ui.text; font.pixelSize: 16; font.weight: Font.DemiBold }
                        Text {
                            Layout.fillWidth: true
                            text: "使用“首次信任”策略成功连接后，服务器指纹会记录在这里。移除后下次连接将重新校验。"
                            color: ui.textSecondary
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: backend.trustedHosts.length === 0
                            text: "还没有记录。使用“首次信任”策略成功连接后，服务器指纹会出现在这里。"
                            color: ui.textTertiary
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 1
                            visible: backend.trustedHosts.length > 0
                            color: ui.divider
                        }
                        Repeater {
                            model: backend.trustedHosts
                            delegate: Item {
                                id: trustedRow
                                required property var modelData
                                Layout.fillWidth: true
                                Layout.preferredHeight: 40

                                RowLayout {
                                    anchors.fill: parent
                                    spacing: 10
                                    Text {
                                        Layout.preferredWidth: 180
                                        text: trustedRow.modelData.host
                                        color: ui.text
                                        font.pixelSize: 13
                                        font.weight: Font.Medium
                                        elide: Text.ElideRight
                                    }
                                    Badge {
                                        text: trustedRow.modelData.algorithm || "未知算法"
                                        showDot: false
                                        tone: "neutral"
                                        Layout.alignment: Qt.AlignVCenter
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: trustedRow.modelData.fingerprint
                                        color: ui.textSecondary
                                        font.pixelSize: 12
                                        elide: Text.ElideMiddle
                                    }
                                    ToolButton {
                                        text: "\uE74D"
                                        font.family: ui.iconFont
                                        font.pixelSize: 14
                                        flat: true
                                        implicitWidth: 34
                                        implicitHeight: 34
                                        Accessible.name: "移除信任 " + trustedRow.modelData.host
                                        ToolTip.visible: hovered
                                        ToolTip.delay: 450
                                        ToolTip.text: "移除信任记录"
                                        onClicked: page.forgetHost(trustedRow.modelData.host)
                                    }
                                }
                            }
                        }
                    }
                }

                // ------------------------------------------------------------ data location
                Card {
                    Layout.fillWidth: true
                    Layout.preferredHeight: dataLayout.implicitHeight + 2 * padding
                    padding: 20

                    ColumnLayout {
                        id: dataLayout
                        anchors.fill: parent
                        spacing: 10

                        Text { text: "数据位置与凭据"; color: ui.text; font.pixelSize: 16; font.weight: Font.DemiBold }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            Text { Layout.preferredWidth: 82; text: "数据库"; color: ui.textSecondary; font.pixelSize: 13 }
                            Text {
                                Layout.fillWidth: true
                                text: backend.dataLocation.database || ""
                                color: ui.text
                                font.pixelSize: 13
                                wrapMode: Text.WrapAnywhere
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            Text { Layout.preferredWidth: 82; text: "日志目录"; color: ui.textSecondary; font.pixelSize: 13 }
                            Text {
                                Layout.fillWidth: true
                                text: backend.dataLocation.logs || ""
                                color: ui.text
                                font.pixelSize: 13
                                wrapMode: Text.WrapAnywhere
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 16
                            Text { Layout.preferredWidth: 82; text: "系统凭据库"; color: ui.textSecondary; font.pixelSize: 13 }
                            Text {
                                Layout.fillWidth: true
                                text: "Windows 凭据管理器 · 服务名 " + (backend.dataLocation.keyring_service || "sshtm.gui")
                                color: ui.text
                                font.pixelSize: 13
                                wrapMode: Text.Wrap
                            }
                        }
                        Text {
                            Layout.fillWidth: true
                            text: "密码与私钥口令只保存在 Windows 凭据管理器中，不会写入数据库或日志。"
                            color: ui.textTertiary
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }
                    }
                }

                Item { Layout.preferredHeight: 2 }
            }
        }
    }
}
