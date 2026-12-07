#!/usr/bin/env bash
set -euo pipefail

healthcheck_host="${1:?Pass an allowed Django Host header}"

if ! address="$(docker compose port web 8000)" || [[ ! "$address" =~ ^127\.0\.0\.1:[0-9]+$ ]]; then
    echo "Expected a loopback port for Compose web:8000, got '${address:-}'" >&2
    docker compose ps >&2
    exit 1
fi

for ((attempt = 1; attempt <= 30; attempt++)); do
    if status="$(curl --silent --show-error --noproxy '*' --max-time 5 \
        --header "Host: $healthcheck_host" --output /dev/null --write-out '%{http_code}' \
        "http://$address/readyz")" && [[ "$status" == 200 ]]; then
        echo "Web is ready after $attempt attempt(s)."
        exit 0
    fi
    echo "Web readiness attempt $attempt returned HTTP ${status:-000}." >&2
    if ((attempt < 30)); then
        sleep 2
    fi
done

echo "Web did not become ready after 30 attempts." >&2
docker compose ps >&2
docker compose logs --tail=100 web >&2
exit 1
