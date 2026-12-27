import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "components"

// Activity log page: newest records on top, level tabs, search, copy/clear, auto-scroll.
Item {
    id: page
    objectName: "logPageRoot"

    property int filterIndex: 0
    property string searchText: ""
    property bool autoScroll: true
    property var filteredLogs: computeFiltered(backend.logs, filterIndex, searchText)

    readonly property int allCount: backend.logs.length
    readonly property int infoCount: backend.logs.filter(function(l) { return l.level === "info" || l.level === "debug" }).length
    readonly property int warningCount: backend.logs.filter(function(l) { return l.level === "warning" }).length
    readonly property int errorCount: backend.logs.filter(function(l) { return l.level === "error" || l.level === "critical" }).length

    signal notify(string kind, string title, string content)

    function computeFiltered(items, filter, query) {
        let rows = items
        if (filter === 1) rows = rows.filter(function(l) { return l.level === "info" || l.level === "debug" })
        else if (filter === 2) rows = rows.filter(function(l) { return l.level === "warning" })
        else if (filter === 3) rows = rows.filter(function(l) { return l.level === "error" || l.level === "critical" })
        const q = String(query || "").trim().toLowerCase()
        if (q.length > 0) {
            rows = rows.filter(function(l) {
                return String(l.message).toLowerCase().indexOf(q) >= 0
            })
        }
        return rows
    }

    function logTone(level) {
        if (level === "warning") return "warning"
        if (level === "error" || level === "critical") return "danger"
        return "info"
    }

    function scrollToNewest() {
        logList.positionViewAtBeginning()
    }

    function ensureNewest() {
        if (autoScroll) scrollToNewest()
    }

    function copyAll() {
        const rows = filteredLogs
        if (rows.length === 0) {
            notify("info", "没有可复制的日志", "当前筛选条件下没有日志。")
            return
        }
        const text = rows.map(function(l) {
            return l.time + "  [" + l.levelLabel + "]  " + l.message
        }).join("\n")
        backend.copyText(text)
        notify("success", "已复制日志", "已复制 " + rows.length + " 条日志到剪贴板。")
    }

    function clearVisibleLogs() {
        backend.clearLogs()
        notify("success", "已清空日志", "本次运行的日志记录已清空。")
    }

    function setAutoScroll(enabled) {
        autoScroll = enabled
        if (enabled) scrollToNewest()
    }

    onFilteredLogsChanged: {
        if (autoScroll) Qt.callLater(scrollToNewest)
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
                Text { text: "活动日志"; color: ui.text; font.pixelSize: 28; font.weight: Font.DemiBold }
                Text {
                    Layout.fillWidth: true
                    text: "查看隧道引擎的最近活动、警告和错误。日志同时写入数据目录下的 logs/sshtm-gui.log。"
                    color: ui.textSecondary
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                }
            }
            Button { text: "复制全部"; onClicked: page.copyAll() }
            Button { text: "清空显示"; enabled: backend.logs.length > 0; onClicked: page.clearVisibleLogs() }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            TabBar {
                id: filterTabs
                objectName: "logFilterTabs"
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                // Equal-width tabs, pinned implicit width to avoid a layout binding loop.
                implicitWidth: 0
                currentIndex: page.filterIndex
                TabButton { text: "全部 " + page.allCount; width: (filterTabs.width - 8) / 4 }
                TabButton { text: "信息 " + page.infoCount; width: (filterTabs.width - 8) / 4 }
                TabButton { text: "警告 " + page.warningCount; width: (filterTabs.width - 8) / 4 }
                TabButton { text: "错误 " + page.errorCount; width: (filterTabs.width - 8) / 4 }
                onCurrentIndexChanged: {
                    if (page.filterIndex !== currentIndex) page.filterIndex = currentIndex
                }
            }
            TextField {
                id: searchField
                objectName: "logSearchField"
                Layout.preferredWidth: 240
                text: page.searchText
                placeholderText: "搜索日志内容…"
                onTextEdited: page.searchText = text
                Accessible.name: "搜索日志"
            }
            Switch {
                objectName: "autoScrollSwitch"
                text: "自动滚动"
                checked: page.autoScroll
                onToggled: {
                    if (page.autoScroll !== checked) page.setAutoScroll(checked)
                }
            }
            Button {
                visible: !page.autoScroll && page.filteredLogs.length > 0
                flat: true
                text: "回到最新"
                onClicked: page.setAutoScroll(true)
            }
        }

        Card {
            Layout.fillWidth: true
            Layout.fillHeight: true
            padding: 0

            ColumnLayout {
                anchors.fill: parent
                spacing: 0

                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 38
                    color: ui.surfaceAlt
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 14
                        anchors.rightMargin: 14
                        spacing: 12
                        Text { Layout.preferredWidth: 150; text: "时间"; color: ui.textSecondary; font.pixelSize: 12; font.weight: Font.DemiBold }
                        Text { Layout.preferredWidth: 66; text: "级别"; color: ui.textSecondary; font.pixelSize: 12; font.weight: Font.DemiBold }
                        Text { Layout.fillWidth: true; text: "消息"; color: ui.textSecondary; font.pixelSize: 12; font.weight: Font.DemiBold }
                    }
                }
                Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: ui.divider }

                Item {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    ListView {
                        id: logList
                        objectName: "logList"
                        anchors.fill: parent
                        clip: true
                        model: page.filteredLogs
                        visible: page.filteredLogs.length > 0
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                        onMovementEnded: {
                            if (page.autoScroll && contentY > 4) page.setAutoScroll(false)
                        }

                        delegate: Item {
                            id: logRow
                            required property var modelData
                            width: ListView.view.width
                            height: 40

                            Rectangle {
                                anchors.fill: parent
                                color: rowHover.hovered ? ui.hover : "transparent"
                            }
                            Rectangle {
                                anchors.bottom: parent.bottom
                                width: parent.width
                                height: 1
                                color: ui.divider
                            }
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 14
                                anchors.rightMargin: 14
                                spacing: 12
                                Text {
                                    Layout.preferredWidth: 150
                                    text: logRow.modelData.time
                                    color: ui.textTertiary
                                    font.pixelSize: 12
                                    verticalAlignment: Text.AlignVCenter
                                }
                                Item {
                                    Layout.preferredWidth: 66
                                    Layout.preferredHeight: 24
                                    Badge {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: logRow.modelData.levelLabel
                                        tone: page.logTone(logRow.modelData.level)
                                    }
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: logRow.modelData.message
                                    color: ui.textSecondary
                                    font.pixelSize: 13
                                    elide: Text.ElideRight
                                    verticalAlignment: Text.AlignVCenter
                                }
                            }
                            HoverHandler { id: rowHover }
                            ToolTip.visible: rowHover.hovered
                            ToolTip.delay: 450
                            ToolTip.text: logRow.modelData.message
                        }
                    }

                    ColumnLayout {
                        objectName: "logEmptyState"
                        anchors.centerIn: parent
                        width: 320
                        spacing: 8
                        visible: page.filteredLogs.length === 0
                        AppIcon {
                            Layout.alignment: Qt.AlignHCenter
                            glyph: "\uE81C"
                            size: 28
                            iconColor: ui.textTertiary
                        }
                        Text {
                            Layout.fillWidth: true
                            horizontalAlignment: Text.AlignHCenter
                            text: "没有符合条件的日志。"
                            color: ui.textSecondary
                            font.pixelSize: 13
                        }
                    }
                }
            }
        }
    }
}
