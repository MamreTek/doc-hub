#!/bin/sh
set -eu
python_bin=${PYTHON:-.venv/bin/python}
"$python_bin" -m ruff check app tests migrations
"$python_bin" -m ruff format --check app tests migrations
