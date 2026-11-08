QT += core gui qml quick quickcontrols2

CONFIG += c++17
TARGET = dler
TEMPLATE = app

SOURCES += \
    src/main.cpp \
    src/backend.cpp \
    src/theme.cpp

HEADERS += \
    src/backend.h \
    src/theme.h

RESOURCES += \
    src/resources.qrc
