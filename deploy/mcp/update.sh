#!/usr/bin/env bash
# Executed by the trusted production deploy identity, never the MCP SSH user.
set -euo pipefail
stage="${1:?staging directory required}"
sha="${2:?image SHA required}"
[[ "$stage" =~ ^/tmp/putevka-mcp-[0-9]+-[0-9]+$ ]]
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
test "$(realpath "$stage")" = "$stage"
test -f "$stage/mcp-image.tar.gz"
# Bootstrap must have supplied the restricted SSH account and dedicated DB role.
sudo -n test -f /etc/putevka-mcp/runtime.env
sudo -n test -f /etc/putevka-mcp/image.env
sudo -n test -f /usr/local/sbin/putevka-mcp-session
image="putevka-development-mcp:$sha"
gzip -dc "$stage/mcp-image.tar.gz" | docker load > /dev/null
sudo -n install -d -m 0700 -o 10001 -g 10001 /opt/putevka-mcp/socket
# Validate and sample the candidate BEFORE switching the image used by new sessions.
# Use the candidate compose file, but the root-owned runtime credentials.
sudo -n env "MCP_IMAGE=$image" /usr/bin/docker --config /etc/putevka-mcp/docker compose \
    --project-name putevka-mcp-check \
    --env-file /etc/putevka-mcp/runtime.env \
    -f "$stage/docker-compose.mcp.yml" \
    run --rm --no-deps -T --interactive=false --entrypoint python development-mcp \
    -m development_mcp.smoke --sample-cases
compose_file=/opt/putevka-mcp/docker-compose.mcp.yml
image_file=/etc/putevka-mcp/image.env
session_command=/usr/local/sbin/putevka-mcp-session

compose() {
    sudo -n /usr/bin/docker --config /etc/putevka-mcp/docker compose \
        --project-name putevka-mcp \
        --env-file /etc/putevka-mcp/runtime.env --env-file "$image_file" \
        -f "$compose_file" "$@"
}

running_shared_containers() {
    sudo -n /usr/bin/docker --config /etc/putevka-mcp/docker ps -q \
        --filter label=com.docker.compose.project=putevka-mcp \
        --filter label=com.docker.compose.service=development-mcp \
        --filter label=com.docker.compose.oneoff=False
}

sudo -n cp "$compose_file" "$compose_file.previous"
sudo -n cp "$image_file" "$image_file.previous"
sudo -n cp "$session_command" "$session_command.previous"
previous_service=$(running_shared_containers)

rollback() {
    trap - ERR
    local failed=0 shared_containers
    local -a container_ids
    shared_containers=$(running_shared_containers) || failed=1
    if [[ -n "$shared_containers" ]]; then
        readarray -t container_ids <<< "$shared_containers"
        sudo -n /usr/bin/docker --config /etc/putevka-mcp/docker stop "${container_ids[@]}" >/dev/null || failed=1
    fi
    sudo -n cp "$compose_file.previous" "$compose_file" || failed=1
    sudo -n cp "$image_file.previous" "$image_file" || failed=1
    if [[ -n "$previous_service" ]]; then
        compose up -d --no-deps --no-build development-mcp || failed=1
    fi
    if (( failed )); then
        printf '%s\n' 'MCP rollback failed; inspect the Compose service.' >&2
    else
        printf '%s\n' 'MCP deployment failed; previous configuration restored.' >&2
    fi
    exit 1
}

trap rollback ERR
sudo -n install -m 0644 -o root -g root "$stage/docker-compose.mcp.yml" "$compose_file"
printf 'MCP_IMAGE=%s\n' "$image" > "$stage/image.env"
sudo -n install -m 0600 -o root -g root "$stage/image.env" "$image_file.next"
sudo -n mv "$image_file.next" "$image_file"
compose up -d --no-deps --no-build development-mcp
sudo -n install -m 0755 -o root -g root "$stage/putevka-mcp-session" "$session_command.next"
ready=false
for attempt in {1..15}; do
    if sudo -n "$session_command.next" --check; then
        ready=true
        break
    fi
    sleep 2
done
"$ready"
sudo -n mv "$session_command.next" "$session_command"
trap - ERR
# Existing one-off containers can finish with their SSH sessions.
rm -- "$stage/mcp-image.tar.gz"
printf '%s\n' 'MCP updated; new SSH sessions use the shared service.'
