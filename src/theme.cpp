#include "theme.h"
#include <QFile>
#include <QTextStream>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QDir>
#include <QProcess>

Theme::Theme(QObject *parent)
    : QObject(parent)
{
    QString stateDir = QStandardPaths::writableLocation(QStandardPaths::HomeLocation)
                       + "/.local/state/omarchy/current/theme";
    m_colorsPath = stateDir + "/colors.toml";
    m_hyprConfigPath = QDir::homePath() + "/.config/hypr/looknfeel.lua";

    m_debounceTimer = new QTimer(this);
    m_debounceTimer->setSingleShot(true);
    m_debounceTimer->setInterval(100);
    connect(m_debounceTimer, &QTimer::timeout, this, [this]() {
        loadAccent();
        loadRadius();
        setupWatcher();
    });

    loadAccent();
    loadRadius();
    setupWatcher();
}

void Theme::refresh()
{
    loadAccent();
    loadRadius();
    setupWatcher();
}

void Theme::loadAccent()
{
    QFile file(m_colorsPath);
    if (!file.open(QIODevice::ReadOnly | QIODevice::Text)) {
        if (m_accent != "#FFD60A") {
            m_accent = "#FFD60A";
            emit accentChanged();
        }
        return;
    }

    QTextStream in(&file);
    QString content = in.readAll();
    file.close();

    QRegularExpression regex("accent\\s*=\\s*\"([^\"]+)\"");
    QRegularExpressionMatch match = regex.match(content);

    if (match.hasMatch()) {
        QString newAccent = match.captured(1);
        if (m_accent != newAccent) {
            m_accent = newAccent;
            emit accentChanged();
        }
    } else if (m_accent != "#FFD60A") {
        m_accent = "#FFD60A";
        emit accentChanged();
    }
}

void Theme::loadRadius()
{
    QProcess proc;
    proc.start("hyprctl", QStringList() << "getoption" << "decoration:rounding");
    proc.waitForFinished(1000);

    QString output = QString::fromUtf8(proc.readAllStandardOutput());
    QRegularExpression regex(R"(\b(\d+)\b)");
    QRegularExpressionMatch match = regex.match(output);

    int newRadius = 0;
    if (match.hasMatch()) {
        newRadius = match.captured(1).toInt();
    }

    if (m_radius != newRadius) {
        m_radius = newRadius;
        emit radiusChanged();
    }
}

void Theme::setupWatcher()
{
    if (m_watcher) {
        m_watcher->deleteLater();
    }

    m_watcher = new QFileSystemWatcher(this);

    if (QFile::exists(m_colorsPath)) {
        m_watcher->addPath(m_colorsPath);
        connect(m_watcher, &QFileSystemWatcher::fileChanged,
                this, &Theme::onThemeFileChanged);
    }

    QString themeDir = QFileInfo(m_colorsPath).absolutePath();
    if (QDir(themeDir).exists()) {
        m_watcher->addPath(themeDir);
        connect(m_watcher, &QFileSystemWatcher::directoryChanged,
                this, &Theme::onThemeFileChanged);
    }
}

void Theme::onThemeFileChanged(const QString &path)
{
    Q_UNUSED(path);
    scheduleRefresh();
}

void Theme::scheduleRefresh()
{
    m_debounceTimer->start();
}
