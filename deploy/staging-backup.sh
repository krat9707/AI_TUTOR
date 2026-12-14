#!/bin/bash
# Capture one consistent Azure staging backup and publish only its encrypted archive.
set -euo pipefail
umask 077

base=/srv/axiom-staging
release=/home/azureuser/axiom-release/deploy
backup_env="$base/backup-b2.env"
recipients="$base/backup-recipients.txt"
backup_client="$base/backup-archive.py"
pg_image=postgres:18-trixie

exec 9>/run/lock/axiom-staging-backup.lock
flock --nonblock 9
test -s "$recipients"
test -s "$backup_client"
test "$(stat -c '%a' "$backup_env")" = 600
command -v age >/dev/null
docker image inspect "$pg_image" >/dev/null

compose=(docker compose --project-name axiom-staging --project-directory "$release"
         --env-file "$base/deployment.env" -f "$release/staging.compose.yml")
image=$(docker inspect --format '{{.Config.Image}}' axiom-staging-web-1)
live_bucket=$(docker exec axiom-staging-web-1 python -c 'import os; print(os.environ["AXIOM_S3_BUCKET"])')
backup_bucket=$(sed -n 's/^B2_BACKUP_BUCKET=//p' "$backup_env")
test -n "$live_bucket"
test -n "$backup_bucket"
test "$live_bucket" != "$backup_bucket"
docker exec axiom-staging-web-1 python -c 'import os; assert os.environ["AXIOM_S3_AVATARS"] == "1"'
test "$(docker inspect --format '{{.State.Running}}' axiom-staging-worker-1)" = true

work=$(mktemp -d /var/tmp/axiom-backup.XXXXXXXX)
paused=0
finish() {
    local result=$?
    if [ "$paused" -eq 1 ]; then
        "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 120 web worker || result=1
    fi
    rm -rf -- "$work"
    exit "$result"
}
trap finish EXIT
trap 'exit 1' INT TERM

bucket() {
    docker run --rm --user 0:0 --env-file "$backup_env" -v "$work:/backup" \
        -v "$backup_client:/app/axiom/backup_archive.py:ro" \
        --entrypoint python "$image" -m axiom.backup_archive "$@"
}
bucket check
# Fail before pausing the application if the recipient file cannot encrypt.
printf '' | age -R "$recipients" >/dev/null
docker exec axiom-staging-web-1 python -c \
    'import os; from pathlib import Path; print(Path(os.environ["PGSSLROOTCERT"]).read_text())' > "$work/postgres-ca.pem"

paused=1
"${compose[@]}" stop web
"${compose[@]}" stop worker

# Supply the database password on stdin to a private pgpass file inside the disposable tools container.
"${compose[@]}" run --no-deps -T --rm web python -c '
import os
from sqlalchemy.engine import make_url
url = make_url(os.environ["DATABASE_URL"])
assert url.query.get("sslmode") == "verify-full"
password = url.password.replace("\\", "\\\\").replace(":", "\\:")
for value in (url.host, str(url.port or 5432), url.username, url.database, "*:*:*:*:" + password):
    assert value and "\n" not in value and "\r" not in value
    print(value)
' | docker run --rm -i --network host --user 0:0 -v "$work:/backup" --entrypoint sh "$pg_image" -ec '
    umask 077
    IFS= read -r PGHOST
    IFS= read -r PGPORT
    IFS= read -r PGUSER
    IFS= read -r PGDATABASE
    PGPASSFILE=$(mktemp)
    trap '\''rm -f "$PGPASSFILE"'\'' EXIT
    cat > "$PGPASSFILE"
    export PGHOST PGPORT PGUSER PGDATABASE PGPASSFILE
    export PGSSLMODE=verify-full PGSSLROOTCERT=/backup/postgres-ca.pem PGCONNECT_TIMEOUT=10
    pg_dump --no-password --format=custom --no-owner --no-privileges --file=/backup/database.dump
    pg_restore --list /backup/database.dump >/dev/null
'
mkdir "$work/avatars"
"${compose[@]}" run --no-deps -T --rm --user 0:0 -v "$work:/backup" web \
    python -m axiom.storage_transfer --restore-to /backup/media --avatars-dir /backup/avatars

"${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 120 web worker
paused=0
tar -C "$work" -cf - database.dump media avatars | age -R "$recipients" -o "$work/snapshot.tar.age"
bucket upload /backup/snapshot.tar.age
