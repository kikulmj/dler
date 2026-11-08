import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import Qt.labs.platform

Dialog {
    id: root
    title: qsTr("Import Cookie File")
    anchors.centerIn: parent
    modal: true
    standardButtons: Dialog.Ok | Dialog.Cancel

    width: 500

    ColumnLayout {
        anchors.fill: parent
        spacing: 12

        Label {
            text: qsTr("Select a Netscape format cookie file (cookies.txt)")
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            TextField {
                id: cookiePathField
                Layout.fillWidth: true
                text: backend.cookiePath
                placeholderText: qsTr("Cookie file path...")
                readOnly: true
            }

            Button {
                text: qsTr("Browse")
                onClicked: fileDialog.open()
            }
        }

        Label {
            text: qsTr("Current: %1").arg(backend.cookiePath !== "" ? backend.cookiePath : qsTr("None"))
            opacity: 0.7
            font.pixelSize: 12
        }

        Button {
            text: qsTr("Clear Cookie")
            enabled: backend.cookiePath !== ""
            onClicked: {
                backend.importCookie("")
                cookiePathField.text = ""
            }
        }
    }

    onAccepted: {
        if (cookiePathField.text !== "") {
            backend.importCookie(cookiePathField.text)
        }
    }

    FileDialog {
        id: fileDialog
        title: qsTr("Select Cookie File")
        fileMode: FileDialog.OpenFile
        nameFilters: [qsTr("Cookie files (*.txt *.cookies)"), qsTr("All files (*)")]
        onAccepted: {
            cookiePathField.text = currentFile.toString().replace("file://", "")
        }
    }
}
