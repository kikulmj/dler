import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Pane {
    id: root
    Layout.fillWidth: true

    Material.elevation: 2

    ColumnLayout {
        anchors.fill: parent
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            TextField {
                id: urlField
                Layout.fillWidth: true
                placeholderText: qsTr("Paste video URL here...")
                text: backend.currentUrl
                onTextChanged: backend.currentUrl = text

                Keys.onReturnPressed: fetchButton.clicked()
                Keys.onEnterPressed: fetchButton.clicked()

                Shortcut {
                    sequence: "Space"
                    context: Qt.WidgetShortcut
                    enabled: urlField.activeFocus
                    onActivated: fetchButton.clicked()
                }
            }

            Button {
                id: fetchButton
                text: qsTr("Fetch")
                enabled: urlField.text !== "" && !backend.loadingInfo
                onClicked: backend.fetchInfo(urlField.text)

                BusyIndicator {
                    anchors.centerIn: parent
                    running: backend.loadingInfo
                    visible: backend.loadingInfo
                    width: 24
                    height: 24
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Button {
                text: qsTr("Cookie")
                onClicked: cookiePicker.open()

                Shortcut {
                    sequence: "C"
                    context: Qt.ApplicationShortcut
                    onActivated: cookiePicker.open()
                }

                Material.background: backend.cookiePath !== "" ? theme.accent : undefined
            }

            Item { Layout.fillWidth: true }

            Label {
                text: backend.cookiePath !== "" ? qsTr("Cookie: %1").arg(backend.cookiePath.split("/").pop()) : ""
                opacity: 0.7
                font.pixelSize: 12
            }
        }
    }
}
