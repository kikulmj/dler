#include <QGuiApplication>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QQuickStyle>
#include <QUrl>
#include "backend.h"
#include "theme.h"

int main(int argc, char *argv[])
{
    QGuiApplication app(argc, argv);
    app.setApplicationName("dler");
    app.setOrganizationName("dler");
    app.setDesktopFileName("dler");

    QQuickStyle::setStyle("Material");

    Backend backend;
    Theme theme;

    QQmlApplicationEngine engine;
    engine.rootContext()->setContextProperty("backend", &backend);
    engine.rootContext()->setContextProperty("theme", &theme);

    engine.load(QUrl(QStringLiteral("qrc:/Main.qml")));

    return app.exec();
}
