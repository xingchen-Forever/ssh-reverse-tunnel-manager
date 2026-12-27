import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// WinUI3-style InfoBar toasts (success / info / warning / error) stacked top-right.
Item {
    id: host
    property int maximum: 4
    readonly property int count: toastModel.count

    function toneColor(kind) {
        if (kind === "success") return ui.success
        if (kind === "warning") return ui.warning
        if (kind === "error") return ui.danger
        return ui.info
    }
    function toneBackground(kind) {
        if (kind === "success") return ui.successSoft
        if (kind === "warning") return ui.warningSoft
        if (kind === "error") return ui.dangerSoft
        return ui.infoSoft
    }
    function toneGlyph(kind) {
        if (kind === "success") return "\uE930"
        if (kind === "warning") return "\uE7BA"
        if (kind === "error") return "\uE783"
        return "\uE946"
    }
    function push(kind, title, content) {
        while (toastModel.count >= maximum) {
            toastModel.remove(0)
        }
        toastModel.append({
            toastId: "" + Date.now() + "-" + (++toastCounter),
            kind: kind || "info",
            title: title || "",
            content: content || "",
            life: (kind === "warning" || kind === "error") ? 5200 : 3800
        })
    }
    function dismiss(id) {
        for (let i = 0; i < toastModel.count; i++) {
            if (toastModel.get(i).toastId === id) {
                toastModel.remove(i)
                return
            }
        }
    }

    property int toastCounter: 0
    ListModel { id: toastModel }

    // Keep the host out of layout flow: children are positioned at the top-right anchor
    // supplied by Main.qml.
    implicitWidth: 0
    implicitHeight: 0

    Column {
        anchors.top: parent.top
        anchors.right: parent.right
        spacing: 8

        Repeater {
            model: toastModel
            delegate: Rectangle {
                id: toast
                required property string toastId
                required property string kind
                required property string title
                required property string content
                required property int life

                width: 380
                height: toastLayout.implicitHeight + 26
                radius: 8
                color: host.toneBackground(kind)
                border.color: Qt.rgba(host.toneColor(kind).r, host.toneColor(kind).g, host.toneColor(kind).b, 0.28)
                border.width: 1

                RowLayout {
                    id: toastLayout
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 14
                    anchors.rightMargin: 8
                    spacing: 10

                    AppIcon {
                        glyph: host.toneGlyph(toast.kind)
                        size: 18
                        iconColor: host.toneColor(toast.kind)
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 1
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Text {
                            Layout.fillWidth: true
                            text: toast.title
                            color: ui.text
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                            wrapMode: Text.Wrap
                            visible: text.length > 0
                        }
                        Text {
                            Layout.fillWidth: true
                            text: toast.content
                            color: ui.textSecondary
                            font.pixelSize: 13
                            wrapMode: Text.Wrap
                            visible: text.length > 0
                        }
                    }
                    ToolButton {
                        text: "\uE711"
                        font.family: ui.iconFont
                        font.pixelSize: 11
                        flat: true
                        implicitWidth: 30
                        implicitHeight: 30
                        Layout.alignment: Qt.AlignTop
                        Accessible.name: "关闭提示"
                        onClicked: host.dismiss(toast.toastId)
                    }
                }

                Timer {
                    interval: toast.life
                    running: true
                    onTriggered: host.dismiss(toast.toastId)
                }
            }
        }
    }
}
