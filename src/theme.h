#pragma once

#include <QObject>
#include <QString>
#include <QFileSystemWatcher>
#include <QTimer>

class Theme : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QString accent READ accent NOTIFY accentChanged)
    Q_PROPERTY(int radius READ radius NOTIFY radiusChanged)

public:
    explicit Theme(QObject *parent = nullptr);

    QString accent() const { return m_accent; }
    int radius() const { return m_radius; }

    Q_INVOKABLE void refresh();

signals:
    void accentChanged();
    void radiusChanged();

private slots:
    void onThemeFileChanged(const QString &path);
    void scheduleRefresh();

private:
    void loadAccent();
    void loadRadius();
    void setupWatcher();

    QString m_accent = "#FFD60A";
    int m_radius = 0;
    QFileSystemWatcher *m_watcher = nullptr;
    QTimer *m_debounceTimer = nullptr;
    QString m_colorsPath;
    QString m_hyprConfigPath;
};
