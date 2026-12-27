import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"

// Tunnels page: WinUI3 summary cards, stock TabBar filters, TextField search,
// ComboBox sorting, a card list with native Switch/CheckBox/ToolButton controls,
// multi-select bar and the recent activity log strip.
Item {
    id: page
    objectName: "tunnelPageRoot"

    property var selectedIds: []
    property int filterIndex: 0
    property string searchText: ""
    property int sortIndex: 0
    property bool activityOpen: false

    // A function call in the binding keeps all inputs reactive, including backend.tunnels.
    property var visibleTunnels: computeVisible(backend.tunnels, filterIndex, searchText, sortIndex)

    readonly property int allCount: backend.tunnels.length
    readonly property int runningCount: backend.tunnels.filter(function(t) { return t.enabled && t.state === "connected" }).length
    readonly property int reconnectCount: backend.tunnels.filter(function(t) { return t.enabled && (t.state === "connecting" || t.state === "reconnecting") }).length
    readonly property int disabledCount: backend.tunnels.filter(function(t) { return !t.enabled }).length
    readonly property var recentLogs: backend.logs.slice(0, 7)

    signal notify(string kind, string title, string content)

    function computeVisible(items, filter, query, sort) {
        let list = items.slice()
        if (filter === 1) list = list.filter(function(t) { return t.enabled && t.state === "connected" })
        else if (filter === 2) list = list.filter(function(t) { return t.enabled && (t.state === "connecting" || t.state === "reconnecting") })
        else if (filter === 3) list = list.filter(function(t) { return !t.enabled })
        const tokens = String(query || "").trim().toLowerCase().split(/\s+/).filter(function(s) { return s.length > 0 })
        if (tokens.length > 0) {
            list = list.filter(function(t) {
                for (let i = 0; i < tokens.length; i++) {
                    if (String(t.search || "").indexOf(tokens[i]) < 0) return false
                }
                return true
            })
        }
        const statusOrder = { connected: 0, reconnecting: 1, connecting: 2, stopped: 3 }
        const typeOrder = { remote: 0, local: 1, dynamic: 2 }
        list.sort(function(a, b) {
            if (sort === 0) {
                const an = String(a.name).toLowerCase(), bn = String(b.name).toLowerCase()
                if (an < bn) return -1
                if (an > bn) return 1
                return a.createdAt - b.createdAt
            }
            if (sort === 1) {
                const d = (statusOrder[a.state] !== undefined ? statusOrder[a.state] : 9)
                        - (statusOrder[b.state] !== undefined ? statusOrder[b.state] : 9)
                return d !== 0 ? d : String(a.name).localeCompare(String(b.name))
            }
            if (sort === 2) {
                const d = (typeOrder[a.type] !== undefined ? typeOrder[a.type] : 9)
                        - (typeOrder[b.type] !== undefined ? typeOrder[b.type] : 9)
                return d !== 0 ? d : String(a.name).localeCompare(String(b.name))
            }
            return b.createdAt - a.createdAt
        })
        return list
    }

    function applyFilter(index) {
        filterIndex = index
        filterTabs.currentIndex = index
    }

    function clearSearch() {
        searchText = ""
        searchField.text = ""
    }

    function clearFilters() {
        applyFilter(0)
        clearSearch()
    }

    function isSelected(id) {
        return selectedIds.indexOf(id) >= 0
    }

    function toggleSelected(id, selected) {
        if (selected) {
            if (!isSelected(id)) selectedIds = selectedIds.concat([id])
        } else if (isSelected(id)) {
            selectedIds = selectedIds.filter(function(x) { return x !== id })
        }
    }

    function clearSelection() {
        selectedIds = []
    }

    function notifyResult(kind, title, content) {
        notify(kind, title, content)
    }

    function addTunnel() {
        tunnelDialog.openTunnel(backend.newTunnel())
    }

    function openEdit(id) {
        const data = backend.tunnelForEdit(id)
        if (!data || !data.id) {
            notify("warning", "隧道已不存在", "该隧道可能已被删除，请刷新后再试。")
            return
        }
        tunnelDialog.openTunnel(data)
    }

    function toggleOne(id, name, enabled) {
        const count = backend.setEnabled([id], enabled)
        if (count > 0) {
            notify("success", enabled ? "已启用隧道" : "已停用隧道",
                   enabled ? "隧道「" + name + "」正在后台连接。" : "隧道「" + name + "」已停用，转发已关闭。")
        } else {
            notify("info", "状态未变化", "隧道「" + name + "」可能已处于该状态或已被删除。")
        }
    }

    function reconnectOne(id, name) {
        const count = backend.reconnect([id])
        if (count > 0) notify("info", "正在重新连接", "已请求立即重连隧道「" + name + "」。")
        else notify("info", "无需重连", "隧道「" + name + "」已停用，启用后才能建立连接。")
    }

    function reconnectAll() {
        const count = backend.reconnectAll()
        if (count > 0) notify("info", "正在重新连接", "已请求立即重连 " + count + " 条启用的隧道。")
        else notify("info", "无需重连", "当前没有启用的隧道。")
    }

    function enableSelected(enabled) {
        const ids = selectedIds.slice()
        if (ids.length === 0) return
        const count = backend.setEnabled(ids, enabled)
        clearSelection()
        if (count > 0) {
            notify("success", enabled ? "已启用隧道" : "已停用隧道",
                   "已" + (enabled ? "启用" : "停用") + " " + count + " 条隧道。")
        } else {
            notify("info", "状态未变化", "所选隧道均已处于目标状态。")
        }
    }

    function reconnectSelected() {
        const ids = selectedIds.slice()
        if (ids.length === 0) return
        const count = backend.reconnect(ids)
        clearSelection()
        if (count > 0) notify("info", "正在重新连接", "已请求立即重连 " + count + " 条隧道。")
        else notify("info", "无需重连", "所选隧道均已停用。")
    }

    function openDelete(ids) {
        deleteDialog.ids = ids.slice()
        deleteDialog.names = backend.tunnels.filter(function(t) { return ids.indexOf(t.id) >= 0 }).map(function(t) { return t.name })
        deleteDialog.open()
    }

    function deleteSelected() {
        if (selectedIds.length > 0) openDelete(selectedIds.slice())
    }

    function confirmDelete() {
        const ids = deleteDialog.ids.slice()
        const names = deleteDialog.names.slice()
        deleteDialog.close()
        const count = backend.deleteTunnels(ids)
        page.clearSelection()
        if (count > 0) {
            page.notify("success", "已删除隧道",
                        count === 1 ? "隧道「" + (names[0] || "") + "」已删除，相关凭据已清除。"
                                    : "已删除 " + count + " 条隧道，相关凭据已清除。")
        } else {
            page.notify("info", "没有删除任何隧道", "目标隧道可能已被移除。")
        }
    }

    function logTone(level) {
        if (level === "warning") return ui.warning
        if (level === "error" || level === "critical") return ui.danger
        if (level === "debug") return ui.textTertiary
        return ui.info
    }

    Connections {
        target: backend
        function onTunnelsChanged() {
            if (page.selectedIds.length === 0) return
            const kept = page.selectedIds.filter(function(id) {
                return backend.tunnels.some(function(t) { return t.id === id })
            })
            if (kept.length !== page.selectedIds.length) page.selectedIds = kept
        }
    }

    Shortcut {
        sequences: ["Delete"]
        enabled: page.selectedIds.length > 0 && !searchField.activeFocus && !tunnelDialog.opened && !deleteDialog.opened
        onActivated: page.deleteSelected()
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 28
        anchors.rightMargin: 28
        anchors.topMargin: 24
        anchors.bottomMargin: 20
        spacing: 14

        // ------------------------------------------------------------- page header
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4
                Text { text: "隧道"; color: ui.text; font.pixelSize: 28; font.weight: Font.DemiBold }
                Text {
                    Layout.fillWidth: true
                    text: "集中管理常驻 SSH 端口转发，网络中断后自动重连。"
                    color: ui.textSecondary
                    font.pixelSize: 13
                }
            }
            Button { objectName: "reconnectAllButton"; text: "重连全部"; onClicked: page.reconnectAll() }
            Button { objectName: "addTunnelButton"; text: "新建隧道"; highlighted: true; onClicked: page.addTunnel() }
        }

        // ------------------------------------------------------------- summary cards
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            StatCard {
                Layout.fillWidth: true
                label: "全部隧道"
                value: "" + page.allCount
                glyph: "\uE8AB"
                toneColor: ui.accent
                toneBack: ui.accentSoft
            }
            StatCard {
                Layout.fillWidth: true
                label: "运行中"
                value: "" + page.runningCount
                glyph: "\uE930"
                toneColor: ui.success
                toneBack: ui.successSoft
            }
            StatCard {
                Layout.fillWidth: true
                label: "重连中"
                value: "" + page.reconnectCount
                glyph: "\uE895"
                toneColor: ui.warning
                toneBack: ui.warningSoft
            }
            StatCard {
                Layout.fillWidth: true
                label: "已停用"
                value: "" + page.disabledCount
                glyph: "\uE71A"
                toneColor: ui.textSecondary
                toneBack: ui.neutralSoft
            }
        }

        // ------------------------------------------------------------- filters / search / sort
        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            TabBar {
                id: filterTabs
                objectName: "tunnelFilterTabs"
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                // TabBar computes implicitWidth from its buttons; the equal-width button
                // bindings below would otherwise form a binding loop with that value.
                implicitWidth: 0
                currentIndex: page.filterIndex
                TabButton { text: "全部 " + page.allCount; width: (filterTabs.width - 8) / 4 }
                TabButton { text: "运行中 " + page.runningCount; width: (filterTabs.width - 8) / 4 }
                TabButton { text: "重连中 " + page.reconnectCount; width: (filterTabs.width - 8) / 4 }
                TabButton { text: "已停用 " + page.disabledCount; width: (filterTabs.width - 8) / 4 }
                onCurrentIndexChanged: {
                    if (page.filterIndex !== currentIndex) page.filterIndex = currentIndex
                }
            }
            TextField {
                id: searchField
                objectName: "tunnelSearchField"
                Layout.preferredWidth: 232
                text: page.searchText
                placeholderText: "搜索名称、服务器、端口或状态…"
                onTextEdited: page.searchText = text
                Accessible.name: "搜索隧道"
            }
            ToolButton {
                visible: page.searchText.length > 0
                text: "\uE711"
                font.family: ui.iconFont
                font.pixelSize: 11
                flat: true
                Layout.preferredWidth: 30
                Layout.preferredHeight: 32
                ToolTip.visible: hovered
                ToolTip.text: "清除搜索"
                ToolTip.delay: 400
                Accessible.name: "清除搜索"
                onClicked: page.clearSearch()
            }
            ComboBox {
                id: sortCombo
                objectName: "sortCombo"
                Layout.preferredWidth: 142
                model: ["按名称", "按状态", "按类型", "按添加时间"]
                currentIndex: page.sortIndex
                onActivated: function(index) { page.sortIndex = index }
                Accessible.name: "排序方式"
            }
        }

        // ------------------------------------------------------------- list / empty state
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 150

            ListView {
                id: tunnelListView
                objectName: "tunnelListView"
                anchors.fill: parent
                clip: true
                spacing: 8
                visible: page.visibleTunnels.length > 0
                model: page.visibleTunnels
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                delegate: Card {
                    id: rowCard
                    required property var modelData
                    required property int index

                    width: ListView.view.width
                    height: 94
                    padding: 0
                    fillColor: rowMouse.containsMouse ? ui.hover : ui.surface
                    strokeColor: ui.border

                    MouseArea {
                        id: rowMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        onDoubleClicked: page.openEdit(rowCard.modelData.id)
                        onPressed: function(mouse) {
                            if (mouse.button === Qt.RightButton) {
                                rowMenu.x = mouse.x
                                rowMenu.y = mouse.y
                                rowMenu.open()
                            }
                        }
                    }

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 8
                        anchors.topMargin: 8
                        anchors.bottomMargin: 8
                        spacing: 8

                        CheckBox {
                            Layout.alignment: Qt.AlignVCenter
                            checked: page.isSelected(rowCard.modelData.id)
                            Accessible.name: "选择隧道 " + rowCard.modelData.name
                            onClicked: page.toggleSelected(rowCard.modelData.id, checked)
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            spacing: 2

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8
                                Text {
                                    Layout.fillWidth: true
                                    text: rowCard.modelData.name
                                    color: ui.text
                                    font.pixelSize: 15
                                    font.weight: Font.DemiBold
                                    elide: Text.ElideRight
                                }
                                Badge {
                                    text: rowCard.modelData.typeLabel
                                    tone: "neutral"
                                    showDot: false
                                    Layout.alignment: Qt.AlignVCenter
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: rowCard.modelData.ssh
                                color: ui.textSecondary
                                font.pixelSize: 12
                                elide: Text.ElideRight
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8
                                Text {
                                    Layout.fillWidth: true
                                    text: rowCard.modelData.route
                                    color: ui.textSecondary
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }
                                Text {
                                    text: rowCard.modelData.authLabel
                                    color: ui.textTertiary
                                    font.pixelSize: 11
                                    Layout.alignment: Qt.AlignVCenter
                                }
                            }
                        }

                        Item {
                            Layout.preferredWidth: statusBadge.implicitWidth
                            Layout.preferredHeight: statusBadge.implicitHeight
                            Layout.alignment: Qt.AlignVCenter
                            Badge {
                                id: statusBadge
                                text: rowCard.modelData.statusLabel + (rowCard.modelData.statusDetail ? " · " + rowCard.modelData.statusDetail : "")
                                tone: rowCard.modelData.statusTone
                                showDot: true
                            }
                            HoverHandler { id: statusHover }
                            ToolTip.visible: statusHover.hovered
                            ToolTip.delay: 350
                            ToolTip.text: rowCard.modelData.statusTooltip
                        }

                        Switch {
                            Layout.alignment: Qt.AlignVCenter
                            checked: rowCard.modelData.enabled
                            Accessible.name: "启用隧道 " + rowCard.modelData.name
                            onToggled: {
                                if (checked !== rowCard.modelData.enabled) {
                                    page.toggleOne(rowCard.modelData.id, rowCard.modelData.name, checked)
                                }
                            }
                        }

                        ToolButton {
                            text: "\uE70F"
                            font.family: ui.iconFont
                            font.pixelSize: 15
                            flat: true
                            implicitWidth: 36
                            implicitHeight: 36
                            Layout.alignment: Qt.AlignVCenter
                            Accessible.name: "编辑隧道 " + rowCard.modelData.name
                            ToolTip.visible: hovered
                            ToolTip.delay: 450
                            ToolTip.text: "编辑隧道"
                            onClicked: page.openEdit(rowCard.modelData.id)
                        }

                        ToolButton {
                            text: "\uE712"
                            font.family: ui.iconFont
                            font.pixelSize: 15
                            flat: true
                            implicitWidth: 36
                            implicitHeight: 36
                            Layout.alignment: Qt.AlignVCenter
                            Accessible.name: "更多操作 " + rowCard.modelData.name
                            ToolTip.visible: hovered
                            ToolTip.delay: 450
                            ToolTip.text: "更多操作"
                            onClicked: {
                                rowMenu.x = 0
                                rowMenu.y = 0
                                rowMenu.open()
                            }
                        }
                    }

                    Menu {
                        id: rowMenu
                        MenuItem {
                            text: "编辑隧道"
                            onTriggered: page.openEdit(rowCard.modelData.id)
                        }
                        MenuItem {
                            text: "立即重连"
                            enabled: rowCard.modelData.enabled
                            onTriggered: page.reconnectOne(rowCard.modelData.id, rowCard.modelData.name)
                        }
                        MenuSeparator {}
                        MenuItem {
                            text: "删除隧道"
                            onTriggered: page.openDelete([rowCard.modelData.id])
                        }
                    }
                }
            }

            ColumnLayout {
                objectName: "emptyState"
                anchors.centerIn: parent
                width: 380
                spacing: 10
                visible: page.visibleTunnels.length === 0

                Rectangle {
                    Layout.alignment: Qt.AlignHCenter
                    width: 64
                    height: 64
                    radius: 16
                    color: ui.accentSoft
                    AppIcon {
                        anchors.centerIn: parent
                        glyph: page.allCount === 0 ? "\uE8AB" : "\uE721"
                        size: 28
                        iconColor: ui.accent
                    }
                }
                Text {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: page.allCount === 0 ? "还没有隧道" : "没有匹配的隧道"
                    color: ui.text
                    font.pixelSize: 20
                    font.weight: Font.DemiBold
                }
                Text {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: page.allCount === 0 ? "添加第一条 SSH 隧道，断线后会自动重连。" : "换个关键词，或清除当前的筛选条件。"
                    color: ui.textSecondary
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                }
                Button {
                    Layout.alignment: Qt.AlignHCenter
                    Layout.topMargin: 4
                    highlighted: page.allCount === 0
                    text: page.allCount === 0 ? "添加隧道" : "清除筛选"
                    onClicked: {
                        if (page.allCount === 0) page.addTunnel()
                        else page.clearFilters()
                    }
                }
            }
        }

        // ------------------------------------------------------------- multi-select bar
        Card {
            objectName: "batchBar"
            Layout.fillWidth: true
            Layout.preferredHeight: 54
            visible: page.selectedIds.length > 0
            padding: 9

            RowLayout {
                anchors.fill: parent
                spacing: 8
                Text {
                    text: "已选择 " + page.selectedIds.length + " 条隧道"
                    color: ui.text
                    font.pixelSize: 13
                    font.weight: Font.Medium
                }
                Item { Layout.fillWidth: true }
                Button { text: "启用"; onClicked: page.enableSelected(true) }
                Button { text: "停用"; onClicked: page.enableSelected(false) }
                Button { text: "立即重连"; onClicked: page.reconnectSelected() }
                Button { text: "删除"; onClicked: page.deleteSelected() }
                Button { text: "取消选择"; flat: true; onClicked: page.clearSelection() }
            }
        }

        // ------------------------------------------------------------- footer hint
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Text {
                Layout.fillWidth: true
                text: "双击编辑 · 勾选多行可批量操作 · 右键更多"
                color: ui.textTertiary
                font.pixelSize: 12
                elide: Text.ElideRight
            }
            Text {
                text: "显示 " + page.visibleTunnels.length + " / " + page.allCount + " 条"
                color: ui.textTertiary
                font.pixelSize: 12
            }
        }

        // ------------------------------------------------------------- activity strip
        Card {
            objectName: "activityCard"
            Layout.fillWidth: true
            Layout.preferredHeight: page.activityOpen ? 46 + Math.max(1, Math.min(7, backend.logs.length)) * 24 + 8 : 44
            padding: 11

            ColumnLayout {
                anchors.fill: parent
                spacing: 3

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    AppIcon { glyph: "\uE81C"; size: 14; iconColor: ui.textSecondary }
                    Text { text: "活动日志"; color: ui.textSecondary; font.pixelSize: 12; font.weight: Font.Medium }
                    Text {
                        Layout.fillWidth: true
                        text: page.activityOpen
                              ? (backend.logs.length > 0 ? "最近 " + Math.min(7, backend.logs.length) + " 条" : "暂无活动日志")
                              : (backend.logs.length > 0 ? backend.logs[0].message : "暂无活动日志")
                        color: backend.logs.length > 0 ? ui.text : ui.textTertiary
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }
                    Text {
                        visible: backend.logs.length > 0 && !page.activityOpen
                        text: backend.logs.length > 0 ? backend.logs[0].shortTime : ""
                        color: ui.textTertiary
                        font.pixelSize: 11
                    }
                    Button {
                        text: page.activityOpen ? "收起" : "展开"
                        flat: true
                        implicitHeight: 26
                        implicitWidth: 58
                        onClicked: page.activityOpen = !page.activityOpen
                    }
                }

                Repeater {
                    model: page.activityOpen ? page.recentLogs : []
                    delegate: RowLayout {
                        required property var modelData
                        Layout.fillWidth: true
                        Layout.preferredHeight: 21
                        spacing: 8
                        Text {
                            text: modelData.shortTime
                            color: ui.textTertiary
                            font.pixelSize: 11
                            Layout.preferredWidth: 58
                        }
                        Rectangle {
                            width: 6
                            height: 6
                            radius: 3
                            color: page.logTone(modelData.level)
                            Layout.alignment: Qt.AlignVCenter
                        }
                        Text {
                            Layout.fillWidth: true
                            text: modelData.message
                            color: ui.textSecondary
                            font.pixelSize: 12
                            elide: Text.ElideRight
                        }
                    }
                }
            }
        }
    }

    // ---------------------------------------------------------------- add/edit dialog
    TunnelDialog {
        id: tunnelDialog
        onSaved: function(created, tunnelId, tunnelName) {
            if (created) {
                page.applyFilter(0)
                page.clearSearch()
                page.notify("success", "已创建隧道", "「" + tunnelName + "」已保存，正在后台连接。")
            } else {
                page.notify("success", "已保存修改", "隧道「" + tunnelName + "」正在按新设置重新连接。")
            }
        }
    }

    // ---------------------------------------------------------------- delete confirmation
    Dialog {
        id: deleteDialog
        objectName: "deleteDialog"
        property var ids: []
        property var names: []

        title: "删除隧道"
        modal: true
        width: 470
        parent: Overlay.overlay
        x: Math.round((parent.width - width) / 2)
        y: Math.round((parent.height - height) / 2)
        closePolicy: Popup.CloseOnEscape

        contentItem: Item {
            implicitWidth: 422
            implicitHeight: 152

            ColumnLayout {
                anchors.fill: parent
                spacing: 12
                Text {
                    Layout.fillWidth: true
                    text: deleteDialog.ids.length === 1
                          ? "确定要删除隧道「" + (deleteDialog.names[0] || "") + "」吗？"
                          : "确定要删除选中的 " + deleteDialog.ids.length + " 条隧道吗？"
                    color: ui.text
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                    wrapMode: Text.Wrap
                }
                Text {
                    Layout.fillWidth: true
                    visible: deleteDialog.ids.length > 1
                    text: deleteDialog.names.slice(0, 3).join("、") + (deleteDialog.names.length > 3 ? " 等" : "")
                    color: ui.textSecondary
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
                RowLayout {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    spacing: 10
                    AppIcon { glyph: "\uE7BA"; size: 16; iconColor: ui.danger; Layout.alignment: Qt.AlignTop; Layout.topMargin: 2 }
                    Text {
                        Layout.fillWidth: true
                        text: "删除后将从列表移除，并清除保存在系统凭据库中的密码或口令。此操作无法撤销。"
                        color: ui.textSecondary
                        font.pixelSize: 13
                        wrapMode: Text.Wrap
                    }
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
                Button { text: "取消"; onClicked: deleteDialog.close() }
                Button {
                    objectName: "confirmDeleteButton"
                    text: "删除"
                    highlighted: true
                    onClicked: page.confirmDelete()
                }
            }
        }
    }
}
