#!/usr/bin/env bash
set -euo pipefail

script="$(cd -- "$(dirname -- "$0")/.." && pwd)/backup-postgres-to-yadisk.sh"
fixture="$(mktemp -d)"
trap 'rm -rf -- "$fixture"' EXIT

export APP_DIR="$fixture/app" BACKUP_DIR="$fixture/backups"
export STATE_DIRECTORY="$fixture/state" UPLOAD_DIR="$fixture/upload"
export RCLONE_REMOTE=test RCLONE_PATH=postgres RETENTION_DAYS=30
export FAKE_EPOCH=1700000000 RCLONE_FAILURE=
mkdir -p "$APP_DIR" "$UPLOAD_DIR" "$fixture/bin"
export PATH="$fixture/bin:$PATH"

cat > "$fixture/bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
case "$5" in
  sh) printf 'fake PostgreSQL archive\n' ;;
  pg_restore) grep -q 'fake PostgreSQL archive' ;;
  *) exit 99 ;;
esac
EOF

cat > "$fixture/bin/date" <<'EOF'
#!/usr/bin/env bash
case "$2" in
  +%s) printf '%s\n' "$FAKE_EPOCH" ;;
  +%Y-%m-%dT%H-%M-%SZ) printf '2023-11-14T22-13-%sZ\n' "${FAKE_EPOCH: -2}" ;;
  *) exit 99 ;;
esac
EOF

cat > "$fixture/bin/rclone" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  copy)
    cp -- "$2"/*.dump "$UPLOAD_DIR/"
    if [[ "$RCLONE_FAILURE" == checksum ]]; then exit 17; fi
    cp -- "$2"/*.sha256 "$UPLOAD_DIR/"
    ;;
  delete)
    if [[ "$RCLONE_FAILURE" == retention ]]; then exit 18; fi
    ;;
  rmdirs) ;;
  *) exit 99 ;;
esac
EOF
chmod +x "$fixture/bin/"*

bash "$script"
test -s "$UPLOAD_DIR/putevka-postgres-2023-11-14T22-13-00Z.dump"
test -s "$UPLOAD_DIR/putevka-postgres-2023-11-14T22-13-00Z.dump.sha256"
test "$(cat "$STATE_DIRECTORY/last-success")" = "$FAKE_EPOCH"
test "$(stat -c %a "$STATE_DIRECTORY")" = 755
test "$(stat -c %a "$STATE_DIRECTORY/last-success")" = 644
SERVICE_RESULT=success bash "$script" --record-result
test "$(cat "$STATE_DIRECTORY/last-result")" = success

touch -t 202001010000 "$STATE_DIRECTORY/last-success"
previous_mtime="$(stat -c %y "$STATE_DIRECTORY/last-success")"
status=0
FAKE_EPOCH=1700000001 RCLONE_FAILURE=checksum bash "$script" || status=$?
test "$status" = 17
test -s "$UPLOAD_DIR/putevka-postgres-2023-11-14T22-13-01Z.dump"
test ! -e "$UPLOAD_DIR/putevka-postgres-2023-11-14T22-13-01Z.dump.sha256"
test "$(cat "$STATE_DIRECTORY/last-success")" = "$FAKE_EPOCH"
test "$(stat -c %y "$STATE_DIRECTORY/last-success")" = "$previous_mtime"
SERVICE_RESULT=exit-code bash "$script" --record-result
test "$(cat "$STATE_DIRECTORY/last-result")" = exit-code

status=0
FAKE_EPOCH=1700000002 RCLONE_FAILURE=retention bash "$script" || status=$?
test "$status" = 18
test -s "$UPLOAD_DIR/putevka-postgres-2023-11-14T22-13-02Z.dump.sha256"
test "$(cat "$STATE_DIRECTORY/last-success")" = 1700000002
test "$(stat -c %y "$STATE_DIRECTORY/last-success")" != "$previous_mtime"

env -u APP_DIR -u BACKUP_DIR SERVICE_RESULT=timeout bash "$script" --record-result
test "$(cat "$STATE_DIRECTORY/last-result")" = timeout
test "$(stat -c %a "$STATE_DIRECTORY/last-result")" = 644
test "$(cat "$STATE_DIRECTORY/last-success")" = 1700000002
