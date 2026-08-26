#!/bin/sh
set -eu
mkdir -p backups
docker compose exec -T db pg_dump -U dochub -d dochub --format=custom > "backups/dochub-$(date +%Y%m%d-%H%M%S).dump"
