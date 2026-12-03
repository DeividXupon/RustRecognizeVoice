.DEFAULT_GOAL := help

.PHONY: help setup dev run build architecture check
.PHONY: bootstrap docker-build docker-up docker-attach docker-down docker-shell
export REPOMIX COCOINDEX

help:
	@printf '%s\n' 'make setup                         Install development tools and Git hooks' \
		'make setup REPOMIX=1 COCOINDEX=1    Also set up and refresh local code indexes' \
		'make bootstrap                     Install local Python, Rust and runtime dependencies' \
		'make docker-build                  Build the Xupon image and install its dependencies' \
		'make docker-up                     Start the Xupon demo container in the background' \
		'make docker-attach                 Open the running Xupon demo in the terminal' \
		'make docker-down                   Stop and remove the Xupon container' \
		'make docker-shell                  Open a shell in the running Xupon container' \
		'make dev                           Start the voice dashboard with keyboard chat' \
		'make dev ARGS="--demo"             Preview the dashboard without audio devices' \
		'make run                           Start voice conversation in the eyes view' \
		'make test-list MODULE=routing        List behavior, owner, test and reproduction command' \
		'make test CASE=routing.retry_after_dispatch  Run one case' \
		'make test MODULE=voice              Run the affected module' \
		'make test-e2e FLOW=voice_interruption  Run a packaged terminal journey' \
		'make test-live-list                  List network and physical device contracts' \
		'make test-live CASE=stt.elevenlabs   Exercise one real network adapter' \
		'make test-catalog                   Validate test discovery and evidence' \
		'make bench-list MODULE=voice        Find Linux voice workloads and budgets' \
		'make bench CASE=voice.turn          Measure the packaged Linux assistant' \
		'make build                         Compile the worker and build both Rust executables' \
		'make architecture                  Check source dependency boundaries' \
		'make check                         Run project checks and tests'

setup:
	bash scripts/setup.sh --dev

bootstrap:
	bash scripts/bootstrap.sh

docker-build:
	docker compose build

docker-up:
	docker compose up --detach --no-build --pull never --wait

# Docker can report a successful detach as an error while the demo stays in the alternate screen.
docker-attach:
	@container_id=$$(docker compose ps --status running --quiet xupon) || exit $$?; \
		test -n "$$container_id" || { echo 'Start Xupon with make docker-up.' >&2; exit 1; }; \
		exec 3>&1; \
		message=$$(docker attach --detach-keys=ctrl-p,ctrl-q "$$container_id" 2>&1 >&3); status=$$?; \
		if [ "$$message" = 'read escape sequence' ]; then \
			printf '\033[?1049l\033[?25h'; \
		else \
			if [ -n "$$message" ]; then printf '%s\n' "$$message" >&2; fi; \
			exit "$$status"; \
		fi

docker-down:
	docker compose down

docker-shell:
	docker compose exec xupon bash

dev:
	@bash scripts/run.sh --audio $(value ARGS)

run:
	@bash scripts/run.sh --eyes $(value ARGS)

build:
	bash scripts/build-check.sh

architecture:
	.venv/bin/python scripts/check-architecture.py

check:
	bash scripts/check.sh

.PHONY: test-list test test-e2e
export MODULE CASE FLOW

test-list:
	@bash scripts/test-scope.sh list

test:
	@bash scripts/test-scope.sh run

test-e2e:
	@bash scripts/test-scope.sh e2e

.PHONY: test-catalog
test-catalog:
	@bash scripts/test-scope.sh validate

.PHONY: bench bench-list bench-build bench-catalog bench-compare bench-pair bench-calibrate
export PROFILE AUDIO OUTPUT BASE CANDIDATE CALIBRATION CONFIRM_BASE CONFIRM_CANDIDATE ENFORCE PAIRS BASE_TREE CANDIDATE_TREE STARTUP
export TARGET DEST BENCH_RELEASE BASE_RELEASE CANDIDATE_RELEASE

bench:
	@bash scripts/bench.sh run

bench-list:
	@bash scripts/bench.sh list

bench-build:
	@bash scripts/bench.sh build

bench-catalog:
	@bash scripts/bench.sh validate

bench-compare:
	@bash scripts/bench.sh compare

bench-pair:
	@bash scripts/bench.sh pair

bench-calibrate:
	@bash scripts/bench.sh calibrate

.PHONY: test-live-list test-live test-hardware
export DEVICE

test-live-list:
	@.venv/bin/python scripts/live.py list

test-live:
	@.venv/bin/python scripts/live.py network

test-hardware:
	@PYTHONPATH=backend .venv/bin/python scripts/live.py hardware
