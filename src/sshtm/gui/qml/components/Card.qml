import QtQuick

// Structural surface for cards. Interactive controls inside remain stock
// QtQuick.Controls FluentWinUI3 controls; this is only the WinUI3 "layer card" surface
// the style does not provide.
Rectangle {
    id: root
    default property alias content: contentArea.data
    property int padding: 20
    property color fillColor: ui.surface
    property color strokeColor: ui.border

    radius: 8
    color: fillColor
    border.color: strokeColor
    border.width: 1
    implicitWidth: 200
    implicitHeight: 100

    Item {
        id: contentArea
        anchors.fill: parent
        anchors.margins: root.padding
    }
}
