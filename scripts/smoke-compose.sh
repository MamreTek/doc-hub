#!/bin/sh
set -eu
docker compose config >/dev/null
docker compose ps
curl --fail --silent http://localhost:8000/health/live >/dev/null
curl --fail --silent http://localhost:8000/health/ready >/dev/null
