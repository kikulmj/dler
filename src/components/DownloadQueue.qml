import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Pane {
    id: root
    Layout.fillWidth: true
    Layout.fillHeight: true

    Material.elevation: 2

    ColumnLayout {
        anchors.fill: parent
        spacing: 8

        RowLayout {
            Layout.fillWidth: true

            Label {
                text: qsTr("Download Queue (%1)").arg(backend.downloadQueue.length)
                font.pixelSize: 16
                font.bold: true
            }

            Item { Layout.fillWidth: true }

            Button {
                text: qsTr("Start All")
                enabled: hasPendingTasks
                onClicked: backend.startQueueDownload()

                property bool hasPendingTasks: {
                    for (var i = 0; i < backend.downloadQueue.length; i++) {
                        var status = backend.downloadQueue[i].status
                        if (status === "pending" || status === "queued" || status === "queued-audio") {
                            return true
                        }
                    }
                    return false
                }
            }

            Button {
                text: qsTr("Clear Done")
                enabled: hasCompletedTasks
                onClicked: backend.clearCompleted()

                property bool hasCompletedTasks: {
                    for (var i = 0; i < backend.downloadQueue.length; i++) {
                        var status = backend.downloadQueue[i].status
                        if (status === "completed" || status === "error" || status === "cancelled") {
                            return true
                        }
                    }
                    return false
                }
            }
        }

        ListView {
            id: queueView
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: backend.downloadQueue
            spacing: 4

            delegate: Pane {
                width: queueView.width
                Material.elevation: 1

                RowLayout {
                    anchors.fill: parent
                    spacing: 12

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 4

                        Label {
                            Layout.fillWidth: true
                            text: modelData.title || modelData.url
                            font.pixelSize: 13
                            elide: Text.ElideRight
                            maximumLineCount: 1
                        }

                        RowLayout {
                            spacing: 8

                            Label {
                                text: statusText
                                font.pixelSize: 11
                                opacity: 0.7

                                property string statusText: {
                                    switch (modelData.status) {
                                        case "pending": return qsTr("Pending")
                                        case "queued": return qsTr("Queued (video)")
                                        case "queued-audio": return qsTr("Queued (audio)")
                                        case "downloading": return qsTr("Downloading...")
                                        case "completed": return qsTr("Completed")
                                        case "error": return qsTr("Error")
                                        case "cancelled": return qsTr("Cancelled")
                                        default: return modelData.status
                                    }
                                }
                            }

                            Label {
                                text: modelData.speed || ""
                                font.pixelSize: 11
                                opacity: 0.6
                                visible: modelData.status === "downloading"
                            }

                            Label {
                                text: modelData.eta ? qsTr("ETA: %1").arg(modelData.eta) : ""
                                font.pixelSize: 11
                                opacity: 0.6
                                visible: modelData.status === "downloading"
                            }

                            Label {
                                text: modelData.error || ""
                                font.pixelSize: 11
                                color: "#f44"
                                visible: modelData.status === "error"
                                elide: Text.ElideRight
                                Layout.fillWidth: true
                            }
                        }

                        ProgressBar {
                            Layout.fillWidth: true
                            value: modelData.progress / 100
                            visible: modelData.status === "downloading"
                            height: 4
                        }
                    }

                    Button {
                        text: qsTr("✕")
                        flat: true
                        onClicked: backend.removeFromQueue(modelData.id)
                        enabled: modelData.status !== "downloading" || backend.activeDownloads > 0
                    }

                    Button {
                        text: qsTr("Cancel")
                        flat: true
                        visible: modelData.status === "downloading"
                        onClicked: backend.cancelDownload(modelData.id)
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                text: qsTr("No downloads in queue")
                opacity: 0.5
                visible: queueView.count === 0
            }
        }
    }
}
