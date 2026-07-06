#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE_DIR="${ROOT}/var/office-empty-profile"
REGISTRY_PATH="${PROFILE_DIR}/providers.json"
OVERRIDES_PATH="${PROFILE_DIR}/runtime_overrides.json"
PORT="${OFFICE_EMPTY_PORT:-8776}"

mkdir -p "${PROFILE_DIR}/artifacts" "${PROFILE_DIR}/logs" "${PROFILE_DIR}/locks" "${PROFILE_DIR}/worktrees" "${PROFILE_DIR}/reference-workspaces"

if [[ ! -f "${REGISTRY_PATH}" ]]; then
  printf '{\n  "providers": []\n}\n' > "${REGISTRY_PATH}"
fi

cat > "${OVERRIDES_PATH}" <<JSON
{
  "OFFICE_PROVIDER_MODE": "empty",
  "PROVIDER_REGISTRY_PATH": "${REGISTRY_PATH}",
  "PLANNER_ENABLED": false,
  "WORKER_ENABLED": false,
  "WORKER_PROVIDER_PRIORITY": "claude,codex,gemini"
}
JSON

cd "${ROOT}"
echo "AI 없는 빈 Office 프로필을 실행합니다."
echo "runtime: ${PROFILE_DIR}"
echo "url: http://127.0.0.1:${PORT}/"

RUNTIME_DIR="${PROFILE_DIR}" \
RUNTIME_OVERRIDE_PATH="${OVERRIDES_PATH}" \
python3 -m multi_ai_orchestrator.cli gui --port "${PORT}"
