#!/usr/bin/env bash
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
exec 9<"$(git rev-parse --git-common-dir)"
flock 9

services=("$@")
publishes_web=false
has_gateway=false
has_web=false
for service in "$@"; do
  case "$service" in
    cmnc-api-gateway) has_gateway=true ;;
    cmnc-web) has_web=true ;;
  esac
done

if [ "$#" -eq 0 ]; then
  publishes_web=true
elif "$has_gateway" || "$has_web"; then
  publishes_web=true
  "$has_gateway" || services+=(cmnc-api-gateway)
  "$has_web" || services+=(cmnc-web)
fi

compose=(docker compose -f infra/docker-compose.yml --env-file .env)
up_args=(-d --build --remove-orphans)
if [ "$#" -gt 0 ]; then
  up_args+=(--no-deps --force-recreate)
fi

if ! "$publishes_web"; then
  "${compose[@]}" up "${up_args[@]}" "${services[@]}"
  exit
fi

export CMNC_BUILD_INFO
CMNC_BUILD_INFO="$(python3 - "$(git rev-parse HEAD)" "$(git rev-list --count HEAD)" "$(date -Iseconds)" <<'PY'
import json
import os
import sys
import tempfile
from pathlib import Path

commit, count, built_at = sys.argv[1:]
state = Path(".build-info.json")
previous = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
# Старый формат хранит только число коммитов.
same_commit = previous.get("git_commit", commit) == commit and previous.get("git_commit_count") == int(count)
number = previous.get("compose_build_number", -1) + 1 if same_commit else 0
build_info = {
    "git_commit": commit,
    "git_commit_count": int(count),
    "compose_build_number": number,
    "version": f"v {count}.{number}",
    "built_at": built_at,
}

# Резервируем номер до запуска, чтобы не переиспользовать его после частичного сбоя.
with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state.parent, delete=False) as file:
    try:
        json.dump(build_info, file, ensure_ascii=False, indent=2)
        file.write("\n")
        file.flush()
        os.fchmod(file.fileno(), 0o644)
        os.replace(file.name, state)
    finally:
        if os.path.exists(file.name):
            os.unlink(file.name)
print(json.dumps(build_info, separators=(",", ":")))
PY
)"
version="$(python3 -c 'import json, os; print(json.loads(os.environ["CMNC_BUILD_INFO"])["version"])')"

printf 'Building CMNC Web and API %s\n' "$version"
"${compose[@]}" up "${up_args[@]}" --wait --wait-timeout 120 "${services[@]}"

for service in cmnc-web cmnc-api-gateway; do
  running_build="$("${compose[@]}" exec -T "$service" printenv CMNC_BUILD_INFO)"
  if [ "$running_build" != "$CMNC_BUILD_INFO" ]; then
    printf 'Deployment verification failed: %s is running a different build.\n' "$service" >&2
    exit 1
  fi
done
printf 'CMNC Web and API deployed: %s\n' "$version"
