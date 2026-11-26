#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$repo_root"

if ! command -v docker >/dev/null 2>&1; then
  printf '%s\n' 'Docker is required for the local v0.3 Airflow demo.' >&2
  exit 1
fi

if [ -n "$(git status --porcelain --untracked-files=normal)" ]; then
  printf '%s\n' 'Commit the v0.3 source tree before running the pinned local demo.' >&2
  exit 1
fi

export EIDOS_CODE_REVISION
EIDOS_CODE_REVISION=$(git rev-parse HEAD)
export AIRFLOW_UID
AIRFLOW_UID=$(id -u)
mkdir -p .airflow-v03 artifacts/v03
chmod 700 .airflow-v03 artifacts/v03

exec docker compose -f docker-compose.v03.yaml "$@"
