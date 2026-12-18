VENV_NAME?=.venv
BUILD_PYTHON?=python3.14
PYTHON?=$(BUILD_PYTHON)
VENV_PYTHON=$(VENV_NAME)/bin/python
UV_SYNC=UV_PROJECT_ENVIRONMENT=$(VENV_NAME) uv sync --locked --no-install-project
BUILD_PYTHON_MAJOR=3
BUILD_PYTHON_MINOR=14
DOCKER_IMAGE="ghcr.io/ethstaker/ethstaker-deposit-cli:latest"

.PHONY: help clean venv_build venv_build_test venv_test venv_lint venv_deposit \
	build_macos build_linux build_docker run_docker binary_venv binary_test

help:
	@echo "clean - remove build and Python file artifacts"
	# Run with venv
	@echo "venv_deposit - run deposit cli with venv"
	@echo "venv_build - install basic dependencies with venv"
	@echo "venv_build_test - install testing dependencies with venv"
	@echo "venv_lint - check style with ruff and mypy with venv"
	@echo "venv_test - run tests with venv"
	@echo "binary_test - build a standalone binary and run the binary_tests release-asset suite with expect"

clean:
	rm -rf $(VENV_NAME)
	rm -rf build/
	rm -rf dist/
	rm -rf *.egg-info
	rm -rf .tox/
	find . -path './.venv' -prune -o -type d \( -name __pycache__ -o -name .mypy_cache -o -name .pytest_cache \) -prune -exec rm -rf {} +

venv_build:
	$(UV_SYNC) --extra test --python "$$(command -v $(PYTHON) || echo $(PYTHON))"

venv_build_test: venv_build

venv_test: venv_build_test
	PYTHONWARNINGS=error::DeprecationWarning,error::PendingDeprecationWarning $(VENV_PYTHON) -m pytest ./tests

venv_lint: venv_build_test
	$(VENV_PYTHON) -m ruff check ./ethstaker_deposit ./tests && $(VENV_PYTHON) -m mypy --config-file mypy.ini -p ethstaker_deposit

venv_deposit: venv_build
	$(VENV_PYTHON) -m ethstaker_deposit $(filter-out $@,$(MAKECMDGOALS))

build_macos: binary_venv
	PYTHONHASHSEED=42 $(VENV_PYTHON) -m PyInstaller ./build_configs/macos/build.spec

build_linux: binary_venv
	PYTHONHASHSEED=42 $(VENV_PYTHON) -m PyInstaller ./build_configs/linux/build.spec

binary_venv:
	@command -v $(BUILD_PYTHON) >/dev/null 2>&1 || { echo "Binary builds require Python 3.14. Install python3.14 or run make BUILD_PYTHON=/path/to/python3.14." >&2; exit 1; }
	$(UV_SYNC) --no-dev --group build --python "$$(command -v $(BUILD_PYTHON))"
	@$(VENV_PYTHON) -c 'import sys; expected=($(BUILD_PYTHON_MAJOR), $(BUILD_PYTHON_MINOR)); actual=sys.version_info[:2]; sys.exit(0 if actual == expected else "Binary builds require Python 3.14")'

# Build a standalone binary for the current platform and run the
# interactive release-asset tests from binary_tests/ against it with expect.
# Requires `expect` on PATH.
binary_test:
	@os=$$(uname -s); \
	if [ "$$os" = "Linux" ]; then \
		$(MAKE) build_linux; \
	elif [ "$$os" = "Darwin" ]; then \
		$(MAKE) build_macos; \
	else \
		echo "binary_test is only supported on Linux and macOS (got $$os)." >&2; \
		exit 1; \
	fi
	bash binary_tests/run_tests.sh ./dist
	bash binary_tests/test_non_interactive.sh ./dist

build_docker:
	@docker build --pull -t $(DOCKER_IMAGE) .

run_docker:
	@docker run -it --rm $(DOCKER_IMAGE) $(filter-out $@,$(MAKECMDGOALS))
