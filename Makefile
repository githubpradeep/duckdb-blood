SHELL := /bin/sh
PREFIX ?= $(HOME)/.local/bin
VERSION := 0.1.0

.PHONY: build check lint test install demo tpch duckdb-bench fuzz triage video dashboard-video terminal-video dist clean

build:
	blood build

check:
	blood check

lint:
	blood lint

test:
	BLOOD_TEST_TIMEOUT_MS=600000 blood test

install:
	./install.sh --prefix "$(PREFIX)"

demo:
	./examples/olap_arena/setup.sh
	./examples/olap_arena/run_demo.sh --open

tpch:
	./examples/tpch_bench/run_tpch.py

duckdb-bench:
	./examples/duckdb_bench/run_bench.py --max-load-cells 200000 --timeout 5

fuzz:
	./examples/differential_fuzz/run_fuzz.py

triage:
	./examples/upstream_triage/run_triage.py --jobs 8 --timeout 3

dashboard-video:
	./examples/olap_arena/setup.sh
	./examples/olap_arena/run_demo.sh
	./examples/olap_arena/record_video.sh

terminal-video:
	./examples/olap_arena/record_terminal_video.sh

video: dashboard-video terminal-video

dist:
	rm -rf dist
	mkdir -p dist
	tar --exclude='.venv' --exclude='data' --exclude='out' \
	    --exclude='examples/olap_arena/data' --exclude='examples/olap_arena/out' \
	    --exclude='examples/olap_arena/.venv' --exclude='.blood' --exclude='duckblood' \
	    -czf "dist/duckblood-$(VERSION).tar.gz" \
	    $(shell ls -A | grep -v '^dist$$')

clean:
	rm -rf dist
