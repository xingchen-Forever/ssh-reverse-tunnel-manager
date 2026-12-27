import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "components"

// Add/edit tunnel form. Built on the FluentWinUI3 Dialog and stock WinUI3 inputs
// (TextField, ComboBox, TabBar, Switch, Button); only the grouping/card styling is local.
Dialog {
    id: dialog
    objectName: "tunnelDialog"

    property var form: ({})
    property var errors: ({})
    property bool editing: false
    property bool saving: false
    property string generalError: ""
    property bool advancedOpen: false
    property bool passwordStored: false
    property bool passphraseStored: false
    property var knownHosts: dialog.hostOptions()
    readonly property var typeValues: ["remote", "local", "dynamic"]
    readonly property var authValues: ["auto", "agent", "key", "password"]
    readonly property var policyValues: ["strict", "accept-new", "insecure"]

    signal saved(bool created, string tunnelId, string tunnelName)

    title: editing ? "编辑隧道" : "新建隧道"
    modal: true
    width: 720
    parent: Overlay.overlay
    x: Math.round((parent.width - width) / 2)
    y: Math.round((parent.height - height) / 2)
    closePolicy: Popup.CloseOnEscape

    function setField(key, value) {
        const next = Object.assign({}, form)
        next[key] = value
        form = next
        if (errors[key] !== undefined) {
            const remaining = Object.assign({}, errors)
            delete remaining[key]
            errors = remaining
        }
        generalError = ""
    }

    function setType(type) {
        if (form.type === type) return
        const old = form.type
        const next = Object.assign({}, form)
        next.type = type
        if (!next.remote_host) next.remote_host = "127.0.0.1"
        if (!next.remote_port) next.remote_port = type === "dynamic" ? "1080" : "8080"
        if (type !== "dynamic" && old === "dynamic") {
            if (!next.local_host) next.local_host = "127.0.0.1"
            if (!next.local_port) next.local_port = "8000"
        }
        form = next
        generalError = ""
    }

    function hostOptions() {
        const seen = {}
        const hosts = []
        const tunnels = backend.tunnels
        for (let i = 0; i < tunnels.length; i++) {
            const host = String(tunnels[i].sshHost || "").trim()
            if (host.length > 0 && !seen[host]) {
                seen[host] = true
                hosts.push(host)
            }
        }
        hosts.sort()
        return hosts
    }

    function openTunnel(tunnel) {
        form = tunnel
        errors = ({})
        generalError = ""
        saving = false
        editing = !!tunnel.id
        advancedOpen = !!tunnel.advanced_expanded
        passwordStored = !!tunnel.has_password
        passphraseStored = !!tunnel.has_passphrase
        open()
        Qt.callLater(function() {
            nameField.forceActiveFocus()
        })
    }

    function payload() {
        const out = Object.assign({}, form)
        // local forwards always listen on loopback; the server always uses the parsed form.
        if (out.type === "local") out.remote_host = "127.0.0.1"
        if (out.type === "dynamic") {
            out.local_host = ""
            out.local_port = ""
        }
        return out
    }

    function submit() {
        if (saving) return
        const res = backend.saveTunnel(payload())
        if (!res.ok) {
            errors = res.errors || ({})
            generalError = res.error || ""
            const adv = ["ssh_config_file", "proxy_jump", "known_hosts_file", "keepalive_interval", "host_key_policy"]
            for (let i = 0; i < adv.length; i++) {
                if (errors[adv[i]] !== undefined) advancedOpen = true
            }
            Qt.callLater(dialog.revealFirstError)
            return
        }
        close()
        saved(!!res.created, res.id || "", res.name || "")
    }

    function findObjectByName(root, name) {
        const children = root.children || []
        for (let i = 0; i < children.length; i++) {
            const child = children[i]
            if (!child) continue
            if (child.objectName === name) return child
            const nested = dialog.findObjectByName(child, name)
            if (nested) return nested
        }
        return null
    }

    function revealFirstError() {
        const controls = {
            name: "nameField",
            ssh_host: "sshHostField",
            ssh_port: "sshPortField",
            username: "usernameField",
            remote_host: "remoteHostField",
            remote_port: "remotePortField",
            local_host: "localHostField",
            local_port: "localPortField",
            key_file: "keyFileField",
            password: "passwordField",
            passphrase: "passphraseField",
            ssh_config_file: "sshConfigField",
            proxy_jump: "proxyJumpField",
            known_hosts_file: "knownHostsField",
            keepalive_interval: "keepaliveField",
            host_key_policy: "policyCombo"
        }
        for (const key in errors) {
            const name = controls[key]
            if (!name) continue
            const target = dialog.findObjectByName(formColumn, name)
            if (!target) continue
            target.forceActiveFocus()
            const flick = formScroll.contentItem
            if (flick) {
                const position = target.mapToItem(formColumn, 0, 0)
                const maxY = Math.max(0, flick.contentHeight - flick.height)
                flick.contentY = Math.max(0, Math.min(maxY, position.y - 88))
            }
            return
        }
    }

    function isPublicListener() {
        if (form.type !== "remote") return false
        const h = String(form.remote_host || "").trim().toLowerCase()
        return h === "*" || h === "0.0.0.0" || h === "::" || h === "[::]"
    }

    function typeDescription(t) {
        if (t === "local") return "把本机端口转发到服务器可访问的地址（ssh -L）。适合经跳板访问内网数据库等。"
        if (t === "dynamic") return "在本机开启 SOCKS5 代理（ssh -D），流量经服务器转发到任意目标。"
        return "把服务器上的端口转发到本机服务（ssh -R）。适合从公网访问内网或本机服务。"
    }

    function authDescription(a) {
        if (a === "agent") return "使用正在运行的 ssh-agent 中的密钥（不读取私钥文件）。"
        if (a === "key") return "使用指定的私钥文件；加密私钥可填写口令并保存到系统凭据库。"
        if (a === "password") return "仅使用 SSH 密码登录，密码保存到系统凭据库。"
        return "默认 SSH 行为：读取 ssh_config，依次尝试 agent 与默认密钥。"
    }

    function targetAddressLabel() {
        return form.type === "local" ? "目标地址（服务器侧）" : "目标地址（本机）"
    }

    function targetPortLabel() {
        return form.type === "local" ? "目标端口（服务器侧）" : "目标端口（本机）"
    }

    function forwardingNote() {
        if (form.type === "dynamic") return "在本机提供 SOCKS5 代理，流量经 SSH 服务器转发；不需要填写目标地址。"
        if (form.type === "local") return "连接后，本机监听端口会经 SSH 服务器转发到上面的目标地址。"
        return "服务器需在 sshd_config 中允许远程端口转发（AllowTcpForwarding）。"
    }

    function routePreview() {
        const host = form.type === "local" ? "127.0.0.1" : (String(form.remote_host || "").trim() || "*")
        const port = String(form.remote_port || "").trim() || "…"
        if (form.type === "dynamic") return "连接后的代理地址  SOCKS5 " + host + ":" + port
        const targetHost = String(form.local_host || "").trim() || "…"
        const targetPort = String(form.local_port || "").trim() || "…"
        return "连接后的转发路径  " + host + ":" + port + " → " + targetHost + ":" + targetPort
    }

    function credentialNote() {
        if (form.auth_method === "key" || form.auth_method === "password")
            return "凭据仅保存在当前 Windows 用户的系统凭据库（Windows 凭据管理器）中，不会写入数据库或日志。"
        return "自动 / Agent 认证使用本机 ssh-agent 与 SSH 配置，不读取或保存额外凭据。"
    }

    function chooseFile(target, title, filters) {
        fileDialog.target = target
        fileDialog.title = title
        fileDialog.nameFilters = filters
        fileDialog.open()
    }

    contentItem: ScrollView {
        id: formScroll
        objectName: "tunnelFormScroll"
        implicitWidth: 672
        implicitHeight: 508
        clip: true
        ScrollBar.vertical.policy: ScrollBar.AsNeeded
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

        ColumnLayout {
            id: formColumn
            objectName: "tunnelFormColumn"
            width: formScroll.availableWidth
            spacing: 15

            Text {
                Layout.fillWidth: true
                text: dialog.editing ? "修改后会按新设置重新连接该隧道。" : "填写服务器与转发目标，保存后立即生效。"
                color: ui.textSecondary
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }

            // ---------------------------------------------------------------- basic
            Text {
                text: "基本信息"
                color: ui.text
                font.pixelSize: 15
                font.weight: Font.DemiBold
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6
                Text { text: "隧道名称"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                TextField {
                    id: nameField
                    objectName: "nameField"
                    Layout.fillWidth: true
                    text: dialog.form.name || ""
                    placeholderText: "例如：家庭 NAS"
                    maximumLength: 60
                    onTextEdited: dialog.setField("name", text)
                }
                FieldError { message: dialog.errors.name || "" }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 8
                Text { text: "转发类型"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                TabBar {
                    id: typeTabs
                    objectName: "typeTabs"
                    Layout.fillWidth: true
                    // Equal-width tabs: width is driven by the layout, so pin the implicit
                    // width that would otherwise loop with the TabButton widths.
                    implicitWidth: 0
                    currentIndex: Math.max(0, dialog.typeValues.indexOf(dialog.form.type))
                    TabButton { text: "远程转发 -R"; width: (typeTabs.width - 8) / 3 }
                    TabButton { text: "本地转发 -L"; width: (typeTabs.width - 8) / 3 }
                    TabButton { text: "动态代理 -D"; width: (typeTabs.width - 8) / 3 }
                    onCurrentIndexChanged: dialog.setType(dialog.typeValues[currentIndex])
                }
                Text {
                    Layout.fillWidth: true
                    text: dialog.typeDescription(dialog.form.type)
                    color: ui.textSecondary
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                }
            }

            // ---------------------------------------------------------------- SSH
            Text {
                text: "SSH 服务器"
                color: ui.text
                font.pixelSize: 15
                font.weight: Font.DemiBold
                Layout.topMargin: 4
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.preferredWidth: 420
                    spacing: 6
                    Text { text: "主机 / ssh_config 别名"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        objectName: "sshHostField"
                        Layout.fillWidth: true
                        text: dialog.form.ssh_host || ""
                        placeholderText: "example.com 或服务器别名"
                        onTextEdited: dialog.setField("ssh_host", text)
                    }
                    FieldError { message: dialog.errors.ssh_host || "" }
                    ComboBox {
                        objectName: "hostSuggestions"
                        Layout.fillWidth: true
                        visible: dialog.knownHosts.length > 0
                        model: ["从已有主机中选择…"].concat(dialog.knownHosts)
                        currentIndex: {
                            const index = dialog.knownHosts.indexOf(String(dialog.form.ssh_host || ""))
                            return index >= 0 ? index + 1 : 0
                        }
                        onActivated: function(index) {
                            if (index > 0) dialog.setField("ssh_host", dialog.knownHosts[index - 1])
                        }
                    }
                }
                ColumnLayout {
                    Layout.preferredWidth: 160
                    spacing: 6
                    Text { text: "端口"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        objectName: "sshPortField"
                        Layout.fillWidth: true
                        text: dialog.form.ssh_port || ""
                        placeholderText: "留空 = 22"
                        validator: IntValidator { bottom: 1; top: 65535 }
                        onTextEdited: dialog.setField("ssh_port", text)
                    }
                    FieldError { message: dialog.errors.ssh_port || "" }
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6
                Text { text: "用户名"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                TextField {
                    objectName: "usernameField"
                    Layout.fillWidth: true
                    text: dialog.form.username || ""
                    placeholderText: "留空 = 当前用户 / ssh_config"
                    onTextEdited: dialog.setField("username", text)
                }
            }

            // ---------------------------------------------------------------- forwarding
            Text {
                text: "转发设置"
                color: ui.text
                font.pixelSize: 15
                font.weight: Font.DemiBold
                Layout.topMargin: 4
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text {
                        text: dialog.form.type === "local" ? "监听地址（固定）" : "监听地址"
                        color: ui.text
                        font.pixelSize: 13
                        font.weight: Font.Medium
                    }
                    TextField {
                        id: remoteHostField
                        objectName: "remoteHostField"
                        Layout.fillWidth: true
                        text: dialog.form.type === "local" ? "127.0.0.1" : (dialog.form.remote_host || "")
                        readOnly: dialog.form.type === "local"
                        placeholderText: dialog.form.type === "remote" ? "127.0.0.1 或 0.0.0.0" : "127.0.0.1"
                        onTextEdited: dialog.setField("remote_host", text)
                    }
                    FieldError { message: dialog.errors.remote_host || "" }
                    Text {
                        Layout.fillWidth: true
                        visible: dialog.isPublicListener()
                        text: "监听地址不是回环地址：需要在服务器的 sshd_config 中启用 GatewayPorts，并确认防火墙允许访问。"
                        color: ui.warning
                        font.pixelSize: 12
                        wrapMode: Text.Wrap
                    }
                }
                ColumnLayout {
                    Layout.preferredWidth: 160
                    spacing: 6
                    Text { text: "监听端口"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        id: remotePortField
                        objectName: "remotePortField"
                        Layout.fillWidth: true
                        text: dialog.form.remote_port || ""
                        placeholderText: "8080"
                        validator: IntValidator { bottom: 1; top: 65535 }
                        onTextEdited: dialog.setField("remote_port", text)
                    }
                    FieldError { message: dialog.errors.remote_port || "" }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                visible: dialog.form.type !== "dynamic"
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text { text: dialog.targetAddressLabel(); color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        id: localHostField
                        objectName: "localHostField"
                        Layout.fillWidth: true
                        text: dialog.form.local_host || ""
                        placeholderText: "127.0.0.1"
                        onTextEdited: dialog.setField("local_host", text)
                    }
                    FieldError { message: dialog.errors.local_host || "" }
                }
                ColumnLayout {
                    Layout.preferredWidth: 160
                    spacing: 6
                    Text { text: dialog.targetPortLabel(); color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        id: localPortField
                        objectName: "localPortField"
                        Layout.fillWidth: true
                        text: dialog.form.local_port || ""
                        placeholderText: "8000"
                        validator: IntValidator { bottom: 1; top: 65535 }
                        onTextEdited: dialog.setField("local_port", text)
                    }
                    FieldError { message: dialog.errors.local_port || "" }
                }
            }
            Text {
                Layout.fillWidth: true
                text: dialog.forwardingNote()
                color: ui.textSecondary
                font.pixelSize: 12
                wrapMode: Text.Wrap
            }
            Rectangle {
                objectName: "routePreview"
                Layout.fillWidth: true
                Layout.preferredHeight: 42
                radius: 4
                color: ui.accentSoft
                Text {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    verticalAlignment: Text.AlignVCenter
                    text: dialog.routePreview()
                    color: ui.text
                    font.pixelSize: 13
                    elide: Text.ElideRight
                }
            }

            // ---------------------------------------------------------------- auth
            Text {
                text: "认证"
                color: ui.text
                font.pixelSize: 15
                font.weight: Font.DemiBold
                Layout.topMargin: 4
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 8
                TabBar {
                    id: authTabs
                    objectName: "authTabs"
                    Layout.fillWidth: true
                    implicitWidth: 0
                    currentIndex: Math.max(0, dialog.authValues.indexOf(dialog.form.auth_method))
                    TabButton { text: "自动"; width: authTabs.width / 4 }
                    TabButton { text: "Agent"; width: authTabs.width / 4 }
                    TabButton { text: "私钥"; width: authTabs.width / 4 }
                    TabButton { text: "密码"; width: authTabs.width / 4 }
                    onCurrentIndexChanged: {
                        const value = dialog.authValues[currentIndex]
                        if (dialog.form.auth_method !== value) dialog.setField("auth_method", value)
                    }
                }
                Text {
                    Layout.fillWidth: true
                    text: dialog.authDescription(dialog.form.auth_method)
                    color: ui.textSecondary
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6
                visible: dialog.form.auth_method === "key"
                Text { text: "私钥文件"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    TextField {
                        objectName: "keyFileField"
                        Layout.fillWidth: true
                        text: dialog.form.key_file || ""
                        placeholderText: "例如：C:\\Users\\你\\.ssh\\id_ed25519"
                        onTextEdited: dialog.setField("key_file", text)
                    }
                    Button {
                        text: "选择…"
                        onClicked: dialog.chooseFile("key_file", "选择私钥文件", ["私钥文件 (*.pem *.key)", "所有文件 (*)"])
                    }
                }
                FieldError { message: dialog.errors.key_file || "" }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6
                visible: dialog.form.auth_method === "key"
                Text { text: "私钥口令（可空）"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                TextField {
                    objectName: "passphraseField"
                    Layout.fillWidth: true
                    text: dialog.form.passphrase || ""
                    placeholderText: dialog.passphraseStored ? "已保存在系统凭据库，留空则保持不变" : "私钥未加密时留空"
                    echoMode: TextInput.Password
                    onTextEdited: dialog.setField("passphrase", text)
                }
                FieldError { message: dialog.errors.passphrase || "" }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6
                visible: dialog.form.auth_method === "password"
                Text { text: "SSH 密码"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                TextField {
                    objectName: "passwordField"
                    Layout.fillWidth: true
                    text: dialog.form.password || ""
                    placeholderText: dialog.passwordStored ? "已保存在系统凭据库，留空则保持不变" : "请输入 SSH 密码"
                    echoMode: TextInput.Password
                    onTextEdited: dialog.setField("password", text)
                }
                FieldError { message: dialog.errors.password || "" }
            }
            Text {
                Layout.fillWidth: true
                text: dialog.credentialNote()
                color: ui.textSecondary
                font.pixelSize: 12
                wrapMode: Text.Wrap
            }

            // ---------------------------------------------------------------- advanced
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 36
                Layout.topMargin: 2
                Rectangle {
                    anchors.fill: parent
                    radius: 4
                    color: advMouse.containsMouse ? ui.hover : "transparent"
                }
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 6
                    spacing: 8
                    AppIcon { glyph: dialog.advancedOpen ? "\uE70E" : "\uE70D"; size: 12; iconColor: ui.textSecondary }
                    Text { text: "高级设置"; color: ui.text; font.pixelSize: 14; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: "SSH 配置、跳板机、主机密钥、保活与启用状态"
                        color: ui.textTertiary
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }
                }
                MouseArea {
                    id: advMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: dialog.advancedOpen = !dialog.advancedOpen
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 14
                visible: dialog.advancedOpen

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text { text: "SSH 配置文件（可选）"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        TextField {
                            id: sshConfigField
                            objectName: "sshConfigField"
                            Layout.fillWidth: true
                            text: dialog.form.ssh_config_file || ""
                            placeholderText: "~/.ssh/config"
                            onTextEdited: dialog.setField("ssh_config_file", text)
                        }
                        Button {
                            text: "选择…"
                            onClicked: dialog.chooseFile("ssh_config_file", "选择 SSH 配置文件", ["SSH 配置 (*.config *.conf)", "所有文件 (*)"])
                        }
                    }
                    FieldError { message: dialog.errors.ssh_config_file || "" }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text { text: "跳板机（可选）"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        id: proxyJumpField
                        objectName: "proxyJumpField"
                        Layout.fillWidth: true
                        text: dialog.form.proxy_jump || ""
                        placeholderText: "user@bastion:2222"
                        onTextEdited: dialog.setField("proxy_jump", text)
                    }
                    FieldError { message: dialog.errors.proxy_jump || "" }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text { text: "主机密钥校验"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    ComboBox {
                        id: policyCombo
                        objectName: "policyCombo"
                        Layout.fillWidth: true
                        model: ["严格校验", "首次信任", "不校验（不推荐）"]
                        currentIndex: Math.max(0, dialog.policyValues.indexOf(dialog.form.host_key_policy))
                        onActivated: function(index) {
                            dialog.setField("host_key_policy", dialog.policyValues[index])
                        }
                    }
                    FieldError { message: dialog.errors.host_key_policy || "" }
                    Text {
                        Layout.fillWidth: true
                        visible: dialog.form.host_key_policy === "insecure"
                        text: "不校验主机密钥会带来中间人攻击风险，仅建议在完全受信任的测试环境中使用。"
                        color: ui.warning
                        font.pixelSize: 12
                        wrapMode: Text.Wrap
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    visible: dialog.form.host_key_policy === "strict"
                    Text { text: "known_hosts 文件（可选）"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        TextField {
                            id: knownHostsField
                            objectName: "knownHostsField"
                            Layout.fillWidth: true
                            text: dialog.form.known_hosts_file || ""
                            placeholderText: "留空使用 ~/.ssh/known_hosts"
                            onTextEdited: dialog.setField("known_hosts_file", text)
                        }
                        Button {
                            text: "选择…"
                            onClicked: dialog.chooseFile("known_hosts_file", "选择 known_hosts 文件", ["known_hosts", "所有文件 (*)"])
                        }
                    }
                    FieldError { message: dialog.errors.known_hosts_file || "" }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text { text: "保活间隔（秒）"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                    TextField {
                        id: keepaliveField
                        objectName: "keepaliveField"
                        Layout.fillWidth: true
                        text: dialog.form.keepalive_interval || ""
                        placeholderText: "15"
                        validator: RegularExpressionValidator { regularExpression: /[0-9]{0,4}(\.[0-9]{0,2})?/ }
                        onTextEdited: dialog.setField("keepalive_interval", text)
                    }
                    Text { Layout.fillWidth: true; text: "0–3600 秒；0 表示关闭保活。"; color: ui.textSecondary; font.pixelSize: 12 }
                    FieldError { message: dialog.errors.keepalive_interval || "" }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Text { text: dialog.editing ? "保持启用" : "保存后立即启用"; color: ui.text; font.pixelSize: 13; font.weight: Font.Medium }
                        Text {
                            Layout.fillWidth: true
                            text: dialog.editing ? "修改后隧道会按新设置重新连接；关闭则保存后保持停用。" : "关闭后先保存，稍后可在列表中手动启用。"
                            color: ui.textSecondary
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }
                    }
                    Switch {
                        checked: !!dialog.form.enabled
                        onToggled: dialog.setField("enabled", checked)
                    }
                }
            }

            FieldError { message: dialog.generalError }
            Item { Layout.preferredHeight: 4 }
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
                text: "取消"
                enabled: !dialog.saving
                onClicked: dialog.close()
            }
            Button {
                text: dialog.editing ? "保存修改" : "创建隧道"
                highlighted: true
                enabled: !dialog.saving
                onClicked: dialog.submit()
            }
        }
    }

    FileDialog {
        id: fileDialog
        property string target: ""
        title: "选择文件"
        fileMode: FileDialog.OpenFile
        onAccepted: {
            if (target) dialog.setField(target, backend.localPath(selectedFile.toString()))
        }
    }

    component FieldError: Text {
        property string message: ""
        visible: message.length > 0
        text: message
        color: ui.danger
        font.pixelSize: 12
        wrapMode: Text.Wrap
        Layout.fillWidth: true
    }
}
