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
            spacing: 12

            Image {
                id: thumbnail
                Layout.preferredWidth: 160
                Layout.preferredHeight: 90
                source: backend.videoInfo.thumbnail
                fillMode: Image.PreserveAspectFit

                Rectangle {
                    anchors.fill: parent
                    color: "#333"
                    visible: parent.status !== Image.Ready
                    z: -1
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4

                Label {
                    Layout.fillWidth: true
                    text: backend.videoInfo.title
                    font.pixelSize: 16
                    font.bold: true
                    wrapMode: Text.Wrap
                    elide: Text.ElideRight
                    maximumLineCount: 2
                }

                Label {
                    text: backend.videoInfo.uploader
                    opacity: 0.7
                    font.pixelSize: 13
                }

                Label {
                    text: backend.videoInfo.duration
                    opacity: 0.6
                    font.pixelSize: 12
                    visible: text !== ""
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Button {
                text: qsTr("Play")
                Layout.fillWidth: true
                onClicked: backend.play(backend.videoInfo.url)

                Shortcut {
                    sequence: "Space"
                    context: Qt.ApplicationShortcut
                    enabled: backend.videoInfo.title !== ""
                    onActivated: backend.play(backend.videoInfo.url)
                }
            }

            Button {
                text: qsTr("Download Video")
                Layout.fillWidth: true
                highlighted: true
                onClicked: backend.download(backend.videoInfo.url)

                Shortcut {
                    sequence: "Return"
                    context: Qt.ApplicationShortcut
                    enabled: backend.videoInfo.title !== ""
                    onActivated: backend.download(backend.videoInfo.url)
                }
            }

            Button {
                text: qsTr("Download Audio")
                Layout.fillWidth: true
                onClicked: backend.downloadAudio(backend.videoInfo.url)
            }

            Button {
                text: qsTr("+ Queue")
                onClicked: {
                    backend.addToQueue(backend.videoInfo.url)
                }
            }
        }
    }
}
