import QtQuick

// Glyph from the Windows icon font (Segoe Fluent Icons / Segoe MDL2 Assets). Qt's
// FluentWinUI3 style ships no general icon library, so the native Windows glyph font is
// used for shell/navigation icons, matching how WinUI apps pick their own icons.
Text {
    id: root
    property string glyph: ""
    property int size: 16
    property color iconColor: ui.text

    text: glyph
    font.family: ui.iconFont
    font.pixelSize: size
    color: root.iconColor
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    renderType: Text.NativeRendering
}
