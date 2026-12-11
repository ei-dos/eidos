#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
project="eidos52-kafka-synthetic"
compose=(docker compose --project-name "$project" --file "$script_dir/compose.yaml")

for resource in container network volume; do
  case "$resource" in
    container) found="$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ;;
    network) found="$(docker network ls -q --filter "label=com.docker.compose.project=$project")" ;;
    volume) found="$(docker volume ls -q --filter "label=com.docker.compose.project=$project")" ;;
  esac
  if [[ -n "$found" ]]; then
    printf 'Refusing to reuse existing E52 %s resources: %s\n' "$resource" "$found" >&2
    exit 2
  fi
done

cleanup() {
  local status=$?
  trap - EXIT
  "${compose[@]}" down --volumes --remove-orphans --rmi local || status=1
  local leftovers=""
  leftovers+="$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
  leftovers+="$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
  leftovers+="$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
  if [[ -n "$leftovers" ]]; then
    printf 'E52 cleanup left Docker resources: %s\n' "$leftovers" >&2
    status=1
  else
    printf 'E52 cleanup verified: project containers, network, volumes, and local runner image removed.\n'
  fi
  exit "$status"
}
trap cleanup EXIT

"${compose[@]}" up --detach --wait kafka baseline sink
"${compose[@]}" build runner
"${compose[@]}" run --rm runner seed
"${compose[@]}" run --rm runner produce
"${compose[@]}" run --rm runner consume-first --max-records 1
"${compose[@]}" run --rm runner consume-restarted
"${compose[@]}" run --rm runner verify
