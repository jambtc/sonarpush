#!/usr/bin/env bash
# Run both CI jobs against disposable services, independently of the app stack.
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
export SP_TEST_UID="$(id -u)" SP_TEST_GID="$(id -g)"
if [[ "$SP_TEST_UID" == 0 ]]; then
    echo "Run this script as a non-root user." >&2
    exit 2
fi
export SP_TEST_RUN="sptest-$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
suffix="${SP_TEST_RUN#sptest-}"
export SP_TEST_SUBNET="10.254.$((16#${suffix:0:2})).$((16#${suffix:2:2} & 240))/28"
export SP_TEST_RESULTS
SP_TEST_RESULTS="$(mktemp -d "${TMPDIR:-/tmp}/sonarpush-check.XXXXXXXX")"
case "$(cd "$SP_TEST_RESULTS" && pwd -P)/" in
    "$root/"*)
        rmdir "$SP_TEST_RESULTS"
        echo "TMPDIR must be outside the source tree." >&2
        exit 2
        ;;
esac
export SP_TEST_SOURCE="$SP_TEST_RESULTS/source"
mkdir "$SP_TEST_SOURCE" "$SP_TEST_RESULTS/output"
# Freeze current bytes, including new files, without importing local settings.
tar -C "$root" --exclude='./.git' --exclude='./.env' --exclude='./.env.*' \
    --exclude='node_modules' --exclude='__pycache__' --exclude='.*_cache' \
    --exclude='./.claude' --exclude='./.codex' --exclude='./.aws' \
    --exclude='./CLAUDE.local.md' --exclude='./app/static/dist' -cf - . |
    tar -C "$SP_TEST_SOURCE" -xf -
cp "$root/.env.example" "$SP_TEST_SOURCE/.env.example"
current_pid=""
compose=(docker compose --env-file /dev/null --project-directory "$root"
    -p "$SP_TEST_RUN" -f "$root/.docker/ci/compose.yml")

cleanup() {
    local result=$? cleanup_result=0
    trap - EXIT
    trap '' INT TERM
    if [[ -n "$current_pid" ]]; then
        kill -TERM "$current_pid" 2>/dev/null || true
        wait "$current_pid" 2>/dev/null || true
    fi
    "${compose[@]}" logs --no-color >"$SP_TEST_RESULTS/services.log" 2>&1 || cleanup_result=1
    "${compose[@]}" ps -a --format json >"$SP_TEST_RESULTS/containers.json" 2>&1 || cleanup_result=1
    "${compose[@]}" down --timeout 10 --volumes --rmi local --remove-orphans \
        >"$SP_TEST_RESULTS/cleanup.log" 2>&1 || cleanup_result=1
    if (( cleanup_result )); then
        echo "Cleanup or evidence capture failed; inspect $SP_TEST_RESULTS (run $SP_TEST_RUN)." >&2
        if (( result == 0 )); then result=1; fi
    fi
    printf '%s\n' "$result" >"$SP_TEST_RESULTS/exit-code"
    echo "Run $SP_TEST_RUN; result $result; evidence: $SP_TEST_RESULTS"
    exit "$result"
}
run_step() {
    "$@" &
    current_pid=$!
    local result=0
    wait "$current_pid" || result=$?
    current_pid=""
    return "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "Run $SP_TEST_RUN; evidence: $SP_TEST_RESULTS"
# Save the identity before creating resources, including partial build failures.
printf '%s\n' "$SP_TEST_RUN" >"$SP_TEST_RESULTS/run-id"
"${compose[@]}" config --quiet
# Validate the application Compose file using only example configuration.
cp "$SP_TEST_SOURCE/.env.example" "$SP_TEST_SOURCE/.env"
docker compose --env-file "$SP_TEST_SOURCE/.env" --project-directory "$SP_TEST_SOURCE" \
    -p "$SP_TEST_RUN" -f "$SP_TEST_SOURCE/docker-compose.yml" config --quiet
rm "$SP_TEST_SOURCE/.env"
run_step "${compose[@]}" build >"$SP_TEST_RESULTS/build.log" 2>&1
run_step "${compose[@]}" run --rm --no-deps frontend >"$SP_TEST_RESULTS/frontend.log" 2>&1
run_step "${compose[@]}" up -d --wait postgres redis >"$SP_TEST_RESULTS/startup.log" 2>&1
run_step "${compose[@]}" run --rm api >"$SP_TEST_RESULTS/python.log" 2>&1
