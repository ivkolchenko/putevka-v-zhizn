#!/bin/sh

set -e

run_python() {
    python -m production_entry web -- "$@"
}

run_python - <<'PY'
import logging
import os, time, sys
from structured_logging import STRUCTURED, event_log

logger = logging.getLogger("database_startup")
if not STRUCTURED:
    logging.basicConfig(level=logging.INFO)
event_log(logger, logging.INFO, "database_waiting")
try:
    import psycopg
except ImportError:
    event_log(logger, logging.ERROR, "database_check_failed", exc_info=True)
    sys.exit(1)

url = os.environ.get("DATABASE_URL")
if not url:
    if not STRUCTURED:
        print("DATABASE_URL is not set")
    sys.exit(2)

# Добавь sslmode, если платформа требует
if "sslmode=" not in url:
    sep = "&" if "?" in url else "?"
    url = url + sep + "sslmode=require"

for i in range(60):
    try:
        with psycopg.connect(url, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute("select 1")
                event_log(logger, logging.INFO, "database_ready")
                sys.exit(0)
    except Exception:
        event_log(logger, logging.WARNING, "database_check_failed", exc_info=True)
        time.sleep(1)

sys.exit(3)
PY

# Create migrations
run_python manage.py makemigrations --noinput

# Apply migrations
run_python manage.py migrate

# Collect static files
run_python manage.py collectstatic --noinput

# Queue existing pending AI work for the external AI service.
run_python manage.py enqueue_ai_tasks

#тестовые данные
#python manage.py loaddata my_study/fixtures/subjects.json
#python manage.py loaddata my_study/fixtures/schools_courses.json

# Create superuser if it doesn't exist
echo "
import os
from django.contrib.auth import get_user_model

User = get_user_model()

user_name = os.environ.get('DJANGO_SUPERUSER_USERNAME', 'admin')
email = os.environ.get('DJANGO_SUPERUSER_EMAIL', '')
password = os.environ.get('DJANGO_SUPERUSER_PASSWORD', '0000')

if not User.objects.filter(username=user_name).exists():
    User.objects.create_superuser(user_name, email, password)
" | run_python manage.py shell

#TODO не хочет запускаться по непонятным причинам
#python manage.py compilemessages

run_python Shadows/notification_worker.py &

# Close database connections at the end of each web request by default.
export DJANGO_DB_CONN_MAX_AGE="${DJANGO_DB_CONN_MAX_AGE:-0}"
export PROMETHEUS_MULTIPROC_DIR=/tmp/putevka-prometheus
mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
find "$PROMETHEUS_MULTIPROC_DIR" -maxdepth 1 -type f -name '*.db' -delete
export DJANGO_HTTP_METRICS_GENERATION="$(date +%s%N)"
if [ "${PUTEVKA_STRUCTURED_LOGS:-0}" = 1 ]; then
    exec python -m production_entry web -m gunicorn Putevka.wsgi:application \
        --config python:Putevka.gunicorn_logging --bind 0.0.0.0:8000 \
        --worker-class gthread --workers 2 --threads 2 --timeout 60
fi
exec gunicorn Putevka.wsgi:application --bind 0.0.0.0:8000 \
    --worker-class gthread --workers 2 --threads 2 --timeout 60
