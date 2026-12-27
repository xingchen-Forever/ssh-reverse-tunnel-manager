import QtQuick

// Small semantic pill used for tunnel types and connection states. Colours are also
// used by the activity log level markers and the engine card.
Rectangle {
    id: root
    property string text: ""
    property string tone: "neutral"
    property bool showDot: true

    function background(t) {
        if (t === "success") return ui.successSoft
        if (t === "warning") return ui.warningSoft
        if (t === "danger") return ui.dangerSoft
        if (t === "info") return ui.infoSoft
        if (t === "accent") return ui.accentSoft
        return ui.neutralSoft
    }
    function foreground(t) {
        if (t === "success") return ui.success
        if (t === "warning") return ui.warning
        if (t === "danger") return ui.danger
        if (t === "info") return ui.info
        if (t === "accent") return ui.accent
        return ui.textSecondary
    }

    implicitWidth: badgeRow.implicitWidth + 18
    implicitHeight: 24
    radius: 12
    color: background(tone)

    Row {
        id: badgeRow
        anchors.centerIn: parent
        spacing: 6
        Rectangle {
            width: 6
            height: 6
            radius: 3
            visible: root.showDot
            color: root.foreground(root.tone)
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            text: root.text
            color: root.foreground(root.tone)
            font.pixelSize: 12
            font.weight: Font.Medium
            anchors.verticalCenter: parent.verticalCenter
        }
    }
}
