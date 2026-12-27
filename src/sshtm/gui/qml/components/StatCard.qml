import QtQuick
import QtQuick.Layouts

// Summary card used by the tunnels page. Reuses the app icon font for its glyph tile.
Card {
    id: root
    property string label: ""
    property string value: ""
    property string glyph: ""
    property color toneColor: ui.accent
    property color toneBack: ui.accentSoft

    padding: 16
    implicitHeight: 94

    RowLayout {
        anchors.fill: parent
        spacing: 12
        Rectangle {
            Layout.preferredWidth: 40
            Layout.preferredHeight: 40
            Layout.alignment: Qt.AlignVCenter
            radius: 8
            color: root.toneBack
            AppIcon {
                anchors.centerIn: parent
                glyph: root.glyph
                size: 18
                iconColor: root.toneColor
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0
            Text {
                text: root.value
                color: ui.text
                font.pixelSize: 26
                font.weight: Font.DemiBold
            }
            Text {
                Layout.fillWidth: true
                text: root.label
                color: ui.textSecondary
                font.pixelSize: 12
                elide: Text.ElideRight
            }
        }
    }
}
