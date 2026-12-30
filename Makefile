.PHONY: help install deps test
PYTHON ?= $(shell command -v python3.11 || command -v python3)
VENV ?= .venv

help:
	@echo 'make install: source install; make deps: create or refresh $(VENV); make test: offline legacy/model checks'
install:
	bash scripts/install.sh

# The environment is created when missing and refreshed when requirements.txt changes.
$(VENV)/.requirements: requirements.txt
	test -x $(VENV)/bin/python || $(PYTHON) -m venv $(VENV)
	if command -v uv >/dev/null; then uv pip install -q --python $(VENV)/bin/python -r requirements.txt; \
	else $(VENV)/bin/python -m ensurepip >/dev/null && $(VENV)/bin/python -m pip install -q -r requirements.txt; fi
	touch $@

deps: $(VENV)/.requirements

test: deps
	$(VENV)/bin/python -B -m unittest discover -s tests -p 'test_*.py'
