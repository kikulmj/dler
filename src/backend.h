#pragma once

#include <QObject>
#include <QProcess>
#include <QJsonObject>
#include <QJsonArray>
#include <QUrl>

struct VideoInfo {
    QString id;
    QString title;
    QString uploader;
    QString duration;
    QString thumbnail;
    QString url;
    QJsonArray formats;
    bool hasAudio = false;
    bool hasVideo = false;
};

struct DownloadTask {
    QString id;
    QString url;
    QString title;
    QString status;
    int progress = 0;
    QString speed;
    QString eta;
    QString error;
};

class Backend : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QString currentUrl READ currentUrl WRITE setCurrentUrl NOTIFY currentUrlChanged)
    Q_PROPERTY(QString cookiePath READ cookiePath WRITE setCookiePath NOTIFY cookiePathChanged)
    Q_PROPERTY(bool loadingInfo READ loadingInfo NOTIFY loadingInfoChanged)
    Q_PROPERTY(QString error READ error NOTIFY errorChanged)
    Q_PROPERTY(QVariantMap videoInfo READ videoInfo NOTIFY videoInfoChanged)
    Q_PROPERTY(QVariantList downloadQueue READ downloadQueue NOTIFY downloadQueueChanged)
    Q_PROPERTY(int activeDownloads READ activeDownloads NOTIFY activeDownloadsChanged)

public:
    explicit Backend(QObject *parent = nullptr);

    QString currentUrl() const { return m_currentUrl; }
    void setCurrentUrl(const QString &url);

    QString cookiePath() const { return m_cookiePath; }
    void setCookiePath(const QString &path);

    bool loadingInfo() const { return m_loadingInfo; }
    QString error() const { return m_error; }
    QVariantMap videoInfo() const;
    QVariantList downloadQueue() const;
    int activeDownloads() const { return m_activeDownloads; }

    Q_INVOKABLE void fetchInfo(const QString &url);
    Q_INVOKABLE void download(const QString &url, const QString &format = "best");
    Q_INVOKABLE void downloadAudio(const QString &url);
    Q_INVOKABLE void play(const QString &url);
    Q_INVOKABLE void importCookie(const QString &path);
    Q_INVOKABLE void addToQueue(const QString &url);
    Q_INVOKABLE void removeFromQueue(const QString &id);
    Q_INVOKABLE void startQueueDownload(const QString &format = "best");
    Q_INVOKABLE void cancelDownload(const QString &id);
    Q_INVOKABLE void clearCompleted();

signals:
    void currentUrlChanged();
    void cookiePathChanged();
    void loadingInfoChanged();
    void errorChanged();
    void videoInfoChanged();
    void downloadQueueChanged();
    void activeDownloadsChanged();
    void infoFetched(const QString &title, const QString &uploader);

private slots:
    void onInfoFinished(int exitCode, QProcess::ExitStatus exitStatus);
    void onDownloadFinished(int exitCode, QProcess::ExitStatus exitStatus);
    void onDownloadReadyRead();

private:
    void setError(const QString &error);
    void clearError();
    QStringList baseArguments() const;
    void startNextDownload();
    void updateTaskProgress(const QString &id, const QString &output);
    QString generateTaskId() const;

    QString m_currentUrl;
    QString m_cookiePath;
    bool m_loadingInfo = false;
    QString m_error;
    VideoInfo m_videoInfo;
    QList<DownloadTask> m_downloadQueue;
    int m_activeDownloads = 0;
    QProcess *m_infoProcess = nullptr;
    QMap<QString, QProcess*> m_downloadProcesses;
};
