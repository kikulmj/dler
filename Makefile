PYTHON ?= python3
PREFIX ?= $(HOME)/.local
LIBDIR := $(PREFIX)/lib/dler

.PHONY: build test install-local

build:
	./bin/build

test:
	./bin/test

install-local: build
	install -d "$(LIBDIR)/dler" "$(PREFIX)/bin"
	install -m644 dler/*.py "$(LIBDIR)/dler/"
	install -Dm755 packaging/dler-launch "$(PREFIX)/bin/dler"
