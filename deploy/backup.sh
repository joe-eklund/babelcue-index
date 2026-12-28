#!/usr/bin/env bash
# Saves the database, encrypts it and uploads it to Backblaze B2. Run every night by
# babelcue-index-backup.timer. Nothing unencrypted is written to the disk.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
compose=${COMPOSE:-docker compose}
: "${B2_ENDPOINT:?}" "${B2_BUCKET:?}" "${B2_KEY_ID:?}" "${B2_KEY:?}" "${BACKUP_PUBLIC_KEY:?}"

file=$(mktemp)
trap 'rm -f "$file"' EXIT
# Sessions stay out: a restored backup should not sign anyone in.
$compose exec -T db pg_dump -U index -Fc --exclude-table-data=token index </dev/null \
	| age -r "$BACKUP_PUBLIC_KEY" > "$file"

region=$(sed -E 's#https?://s3\.([^.]+)\..*#\1#' <<< "$B2_ENDPOINT")
name="index-$(date -u +%Y-%m-%dT%H%M%SZ).dump.age"
# The key goes in through stdin, so it does not show up in the list of processes.
curl --config - --fail-with-body --silent --show-error --retry 3 --max-time 600 \
	--aws-sigv4 "aws:amz:$region:s3" --upload-file "$file" "$B2_ENDPOINT/$B2_BUCKET/$name" \
	<<< "user = \"$B2_KEY_ID:$B2_KEY\""

$compose exec -T app python -m app.cli backup-done </dev/null
echo "Saved $name ($(wc -c < "$file" | tr -d ' ') bytes)"
