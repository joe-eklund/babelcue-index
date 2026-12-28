#!/usr/bin/env bash
# Replaces the whole database with an unencrypted dump from stdin. See deploy/README.md.
set -euo pipefail
cd "$(dirname "$0")/.."
compose=${COMPOSE:-docker compose}
if [ "${1:-}" != --replace-everything ]; then
	echo "This replaces all data on this server. Run it with --replace-everything." >&2
	exit 1
fi
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT
cat > "$dump"
# Read it once before anything is changed: a broken file must not cost the data.
$compose exec -T db pg_restore --list < "$dump" > /dev/null
$compose stop app
$compose exec -T db pg_restore -U index -d index --clean --if-exists --single-transaction --no-owner < "$dump"
$compose start app
echo "Restored."
