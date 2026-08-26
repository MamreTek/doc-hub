#!/bin/sh
set -eu
python_bin=${PYTHON:-.venv/bin/python}
"$python_bin" -m pytest tests/test_tenant_isolation.py
