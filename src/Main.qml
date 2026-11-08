import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import QtQuick.Dialogs

ApplicationWindow {
    id: window
    width: 900
    height: 700
    visible: true
    title: qsTr("dler")

    Material.theme: Material.Dark
    Material.accent: theme.accent
    Material.roundedScale: theme.radius > 0 ? Material.Medium : Material.NotRounded

    color: "#1a1a1a"

    property var hoveredPosition: Qt.point(width / 2, height / 2)

    HoverHandler {
        id: hoverHandler
        onPointChanged: hoveredPosition = Qt.point(point.position.x, point.position.y)
    }

    Shortcut {
        sequence: "Q"
        context: Qt.ApplicationShortcut
        onActivated: {
            if (backend.activeDownloads > 0) {
                confirmQuitDialog.open()
            } else {
                Qt.quit()
            }
        }
    }

    Shortcut {
        sequence: "?"
        context: Qt.ApplicationShortcut
        onActivated: shortcutsOverlay.visible = !shortcutsOverlay.visible
    }

    Shortcut {
        sequence: "Ctrl+N"
        context: Qt.ApplicationShortcut
        onActivated: urlField.forceActiveFocus()
    }

    Shortcut {
        sequence: "Ctrl+V"
        context: Qt.ApplicationShortcut
        onActivated: {
            urlField.text = ""
            urlField.paste()
            fetchButton.clicked()
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 20
        spacing: 16

        UrlInput {
            id: urlInput
            Layout.fillWidth: true
        }

        VideoInfo {
            id: videoInfo
            Layout.fillWidth: true
            visible: backend.videoInfo.title !== ""
        }

        DownloadQueue {
            id: downloadQueue
            Layout.fillWidth: true
            Layout.fillHeight: true
        }
    }

    CookiePicker {
        id: cookiePicker
    }

    Dialog {
        id: confirmQuitDialog
        title: qsTr("Quit?")
        anchors.centerIn: parent
        modal: true
        standardButtons: Dialog.Yes | Dialog.No

        Label {
            text: qsTr("Downloads in progress. Quit anyway?")
        }

        onAccepted: Qt.quit()
    }

    Dialog {
        id: shortcutsOverlay
        title: qsTr("Keyboard Shortcuts")
        anchors.centerIn: parent
        modal: true
        standardButtons: Dialog.Ok
        width: 400

        ColumnLayout {
            spacing: 8

            RowLayout {
                Label { text: "Q"; font.bold: true; Layout.preferredWidth: 100 }
                Label { text: qsTr("Quit") }
            }
            RowLayout {
                Label { text: "?"; font.bold: true; Layout.preferredWidth: 100 }
                Label { text: qsTr("Toggle shortcuts") }
            }
            RowLayout {
                Label { text: "Ctrl+N"; font.bold: true; Layout.preferredWidth: 100 }
                Label { text: qsTr("Focus URL input") }
            }
            RowLayout {
                Label { text: "Ctrl+V"; font.bold: true; Layout.preferredWidth: 100 }
                Label { text: qsTr("Paste and fetch") }
            }
            RowLayout {
                Label { text: "Space"; font.bold: true; Layout.preferredWidth: 100 }
                Label { text: qsTr("Download / Play") }
            }
            RowLayout {
                Label { text: "C"; font.bold: true; Layout.preferredWidth: 100 }
                Label { text: qsTr("Import cookie") }
            }
        }
    }

    MessageDialog {
        id: errorMessage
        title: qsTr("Error")
        buttons: MessageDialog.Ok
    }

    Connections {
        target: backend
        function onErrorChanged() {
            if (backend.error !== "") {
                errorMessage.text = backend.Error
                errorMessage.open()
            }
        }
    }
}
