#include "backend.h"
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonArray>
#include <QStandardPaths>
#include <QDir>
#include <QRegularExpression>
#include <QUuid>

Backend::Backend(QObject *parent)
    : QObject(parent)
{
}

void Backend::setCurrentUrl(const QString &url)
{
    if (m_currentUrl != url) {
        m_currentUrl = url;
        emit currentUrlChanged();
    }
}

void Backend::setCookiePath(const QString &path)
{
    if (m_cookiePath != path) {
        m_cookiePath = path;
        emit cookiePathChanged();
    }
}

QVariantMap Backend::videoInfo() const
{
    QVariantMap map;
    map["id"] = m_videoInfo.id;
    map["title"] = m_videoInfo.title;
    map["uploader"] = m_videoInfo.uploader;
    map["duration"] = m_videoInfo.duration;
    map["thumbnail"] = m_videoInfo.thumbnail;
    map["url"] = m_videoInfo.url;
    map["hasAudio"] = m_videoInfo.hasAudio;
    map["hasVideo"] = m_videoInfo.hasVideo;

    QVariantList formats;
    for (const auto &fmt : m_videoInfo.formats) {
        QJsonObject obj = fmt.toObject();
        QVariantMap format;
        format["format_id"] = obj["format_id"].toString();
        format["ext"] = obj["ext"].toString();
        format["resolution"] = obj["resolution"].toString();
        format["fps"] = obj["fps"].toInt();
        format["vcodec"] = obj["vcodec"].toString();
        format["acodec"] = obj["acodec"].toString();
        format["filesize"] = obj["filesize"].toVariant();
        formats.append(format);
    }
    map["formats"] = formats;

    return map;
}

QVariantList Backend::downloadQueue() const
{
    QVariantList list;
    for (const auto &task : m_downloadQueue) {
        QVariantMap map;
        map["id"] = task.id;
        map["url"] = task.url;
        map["title"] = task.title;
        map["status"] = task.status;
        map["progress"] = task.progress;
        map["speed"] = task.speed;
        map["eta"] = task.eta;
        map["error"] = task.error;
        list.append(map);
    }
    return list;
}

void Backend::fetchInfo(const QString &url)
{
    if (m_loadingInfo) {
        return;
    }

    clearError();
    m_loadingInfo = true;
    emit loadingInfoChanged();

    setCurrentUrl(url);

    m_infoProcess = new QProcess(this);
    connect(m_infoProcess, QOverload<int, QProcess::ExitStatus>::of(&QProcess::finished),
            this, &Backend::onInfoFinished);

    QStringList args = baseArguments();
    args << "--dump-json" << "--no-playlist" << url;

    m_infoProcess->start("yt-dlp", args);
}

void Backend::onInfoFinished(int exitCode, QProcess::ExitStatus exitStatus)
{
    m_loadingInfo = false;
    emit loadingInfoChanged();

    if (exitStatus != QProcess::NormalExit || exitCode != 0) {
        QString error = QString::fromUtf8(m_infoProcess->readAllStandardError());
        setError(error.isEmpty() ? tr("Failed to fetch video info") : error);
        m_infoProcess->deleteLater();
        m_infoProcess = nullptr;
        return;
    }

    QByteArray data = m_infoProcess->readAllStandardOutput();
    QJsonDocument doc = QJsonDocument::fromJson(data);

    if (!doc.isObject()) {
        setError(tr("Invalid response from yt-dlp"));
        m_infoProcess->deleteLater();
        m_infoProcess = nullptr;
        return;
    }

    QJsonObject obj = doc.object();
    m_videoInfo.id = obj["id"].toString();
    m_videoInfo.title = obj["title"].toString();
    m_videoInfo.uploader = obj["uploader"].toString();
    m_videoInfo.duration = obj["duration_string"].toString();
    m_videoInfo.thumbnail = obj["thumbnail"].toString();
    m_videoInfo.url = obj["webpage_url"].toString();
    m_videoInfo.formats = obj["formats"].toArray();
    m_videoInfo.hasAudio = obj["acodec"].toString() != "none";
    m_videoInfo.hasVideo = obj["vcodec"].toString() != "none";

    emit videoInfoChanged();
    emit infoFetched(m_videoInfo.title, m_videoInfo.uploader);

    m_infoProcess->deleteLater();
    m_infoProcess = nullptr;
}

void Backend::download(const QString &url, const QString &format)
{
    DownloadTask task;
    task.id = generateTaskId();
    task.url = url;
    task.title = m_videoInfo.title.isEmpty() ? url : m_videoInfo.title;
    task.status = "queued";
    m_downloadQueue.append(task);
    emit downloadQueueChanged();

    startNextDownload();
}

void Backend::downloadAudio(const QString &url)
{
    DownloadTask task;
    task.id = generateTaskId();
    task.url = url;
    task.title = m_videoInfo.title.isEmpty() ? url : m_videoInfo.title;
    task.status = "queued-audio";
    m_downloadQueue.append(task);
    emit downloadQueueChanged();

    startNextDownload();
}

void Backend::play(const QString &url)
{
    QStringList args;
    if (!m_cookiePath.isEmpty()) {
        args << "--ytdl-raw-options=cookies=" + m_cookiePath;
    }
    args << url;

    QProcess::startDetached("mpv", args);
}

void Backend::importCookie(const QString &path)
{
    if (QFile::exists(path)) {
        setCookiePath(path);
    } else {
        setError(tr("Cookie file not found"));
    }
}

void Backend::addToQueue(const QString &url)
{
    DownloadTask task;
    task.id = generateTaskId();
    task.url = url;
    task.title = url;
    task.status = "pending";
    m_downloadQueue.append(task);
    emit downloadQueueChanged();
}

void Backend::removeFromQueue(const QString &id)
{
    for (int i = 0; i < m_downloadQueue.size(); ++i) {
        if (m_downloadQueue[i].id == id) {
            if (m_downloadQueue[i].status == "downloading") {
                cancelDownload(id);
            }
            m_downloadQueue.removeAt(i);
            emit downloadQueueChanged();
            break;
        }
    }
}

void Backend::startQueueDownload(const QString &format)
{
    for (auto &task : m_downloadQueue) {
        if (task.status == "pending" || task.status == "queued" || task.status == "queued-audio") {
            if (format == "audio") {
                task.status = "queued-audio";
            } else {
                task.status = "queued";
            }
        }
    }
    emit downloadQueueChanged();
    startNextDownload();
}

void Backend::cancelDownload(const QString &id)
{
    if (m_downloadProcesses.contains(id)) {
        QProcess *proc = m_downloadProcesses[id];
        proc->kill();
        proc->deleteLater();
        m_downloadProcesses.remove(id);
        m_activeDownloads--;
        emit activeDownloadsChanged();
    }

    for (auto &task : m_downloadQueue) {
        if (task.id == id) {
            task.status = "cancelled";
            break;
        }
    }
    emit downloadQueueChanged();
}

void Backend::clearCompleted()
{
    for (int i = m_downloadQueue.size() - 1; i >= 0; --i) {
        const auto &status = m_downloadQueue[i].status;
        if (status == "completed" || status == "error" || status == "cancelled") {
            m_downloadQueue.removeAt(i);
        }
    }
    emit downloadQueueChanged();
}

void Backend::startNextDownload()
{
    const int maxConcurrent = 3;
    if (m_activeDownloads >= maxConcurrent) {
        return;
    }

    for (auto &task : m_downloadQueue) {
        if (task.status == "queued" || task.status == "queued-audio") {
            task.status = "downloading";
            task.progress = 0;

            QProcess *proc = new QProcess(this);
            m_downloadProcesses[task.id] = proc;
            m_activeDownloads++;
            emit activeDownloadsChanged();

            connect(proc, QOverload<int, QProcess::ExitStatus>::of(&QProcess::finished),
                    this, &Backend::onDownloadFinished);
            connect(proc, &QProcess::readyReadStandardOutput, this, &Backend::onDownloadReadyRead);
            connect(proc, &QProcess::readyReadStandardError, this, &Backend::onDownloadReadyRead);

            proc->setProperty("taskId", task.id);

            QStringList args = baseArguments();
            args << "--newline" << "--no-playlist";

            if (task.status == "queued-audio") {
                args << "-x" << "--audio-format" << "mp3" << "--audio-quality" << "0";
            } else {
                args << "-f" << "bestvideo+bestaudio/best";
            }

            QString downloadDir = QStandardPaths::writableLocation(QStandardPaths::DownloadLocation);
            args << "-o" << downloadDir + "/%(title)s.%(ext)s";

            args << task.url;

            proc->start("yt-dlp", args);
            emit downloadQueueChanged();

            if (m_activeDownloads >= maxConcurrent) {
                break;
            }
        }
    }
}

void Backend::onDownloadFinished(int exitCode, QProcess::ExitStatus exitStatus)
{
    QProcess *proc = qobject_cast<QProcess*>(sender());
    if (!proc) return;

    QString taskId = proc->property("taskId").toString();
    m_downloadProcesses.remove(taskId);
    m_activeDownloads--;
    emit activeDownloadsChanged();

    for (auto &task : m_downloadQueue) {
        if (task.id == taskId) {
            if (exitCode == 0 && exitStatus == QProcess::NormalExit) {
                task.status = "completed";
                task.progress = 100;
            } else {
                task.status = "error";
                task.error = QString::fromUtf8(proc->readAllStandardError());
            }
            break;
        }
    }

    emit downloadQueueChanged();
    proc->deleteLater();

    startNextDownload();
}

void Backend::onDownloadReadyRead()
{
    QProcess *proc = qobject_cast<QProcess*>(sender());
    if (!proc) return;

    QString taskId = proc->property("taskId").toString();
    QByteArray data = proc->readAllStandardOutput() + proc->readAllStandardError();
    QString output = QString::fromUtf8(data);

    updateTaskProgress(taskId, output);
}

void Backend::updateTaskProgress(const QString &id, const QString &output)
{
    static QRegularExpression progressRegex(R"(\[download\]\s+([\d.]+)%.*?at\s+([\d.]+\w+/s).*?ETA\s+([\d:]+))");
    static QRegularExpression titleRegex(R"(\[download\] Destination: (.+))");

    for (auto &task : m_downloadQueue) {
        if (task.id == id) {
            QRegularExpressionMatch match = progressRegex.match(output);
            if (match.hasMatch()) {
                task.progress = match.captured(1).toDouble();
                task.speed = match.captured(2);
                task.eta = match.captured(3);
                emit downloadQueueChanged();
            }

            QRegularExpressionMatch titleMatch = titleRegex.match(output);
            if (titleMatch.hasMatch() && task.title == task.url) {
                task.title = titleMatch.captured(1);
                emit downloadQueueChanged();
            }
            break;
        }
    }
}

QString Backend::generateTaskId() const
{
    return QUuid::createUuid().toString(QUuid::WithoutBraces).left(8);
}

QStringList Backend::baseArguments() const
{
    QStringList args;
    if (!m_cookiePath.isEmpty()) {
        args << "--cookies" << m_cookiePath;
    }
    return args;
}

void Backend::setError(const QString &error)
{
    if (m_error != error) {
        m_error = error;
        emit errorChanged();
    }
}

void Backend::clearError()
{
    if (!m_error.isEmpty()) {
        m_error.clear();
        emit errorChanged();
    }
}
