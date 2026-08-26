#!/bin/sh
set -eu
python_bin=${PYTHON:-.venv/bin/python}
"$python_bin" -m pytest --cov=app --cov-report=term-missing
