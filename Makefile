# Entry points for a Linux or macOS shell; on Windows, run the commands directly ("uv run python -m
# overpressure ...", "uv run python -m unittest"). uv runs Python 3.12 or newer (pyproject.toml), as the app
# carries; inside the build container its own python3 runs the tests. The builds' Linux side runs in the build
# container on every host (docs/internals/steps.md#linux-root-steps).
PYTHON ?= python3
UV ?= uv
DEVICE ?= phoenix

.PHONY: help test container-test lint format

help: ## list the targets
	@grep -hE '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

test: ## host tests of the package and every headset: no hardware, seconds
	$(PYTHON) -m unittest
	@for t in tests/test_*.sh devices/*/tests/test_*.sh; do echo "$$t"; bash "$$t" || exit 1; done

container-test: ## the same tests in the build container, as root (any host with Docker or Podman)
	$(UV) run python -m overpressure container run -- make test

# The headsets in devices/ are their own repositories, ignored here: named explicitly, ruff and ty check them too.
HEADSETS = $(wildcard devices/*/headset.json)
HEADSET_DIRS = $(patsubst %/headset.json,%,$(HEADSETS))

lint: ## formatting, lint and types: ruff and ty, through uv, here and in each headset in devices/
	$(UV) run ruff format --check . $(HEADSET_DIRS)
	$(UV) run ruff check . $(HEADSET_DIRS)
	$(UV) run ty check . $(HEADSET_DIRS)

format: ## format the Python code and apply ruff's safe fixes, here and in each headset in devices/
	$(UV) run ruff format . $(HEADSET_DIRS)
	$(UV) run ruff check --fix . $(HEADSET_DIRS)

# The headset's own targets (DEVICE=codename).
-include devices/$(DEVICE)/device.mk
