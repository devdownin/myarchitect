#!/bin/sh
set -eu

if [ "${REPOWISE_ACCEPT_AGPL_LICENSE:-false}" != "true" ]; then
  echo "ERROR: Repowise est distribué sous licence AGPL-3.0-or-later (copyleft réseau)." >&2
  echo "Définissez REPOWISE_ACCEPT_AGPL_LICENSE=true pour confirmer son usage opt-in dans ce sidecar isolé." >&2
  exit 1
fi

if [ ! -d /target ] || [ -z "$(ls -A /target 2>/dev/null || true)" ]; then
  echo "ERROR: /target est absent ou vide. Montez le dépôt cible en lecture seule sur /target:ro." >&2
  exit 1
fi

# Compose transmet une clé vide quand elle n'est pas renseignée ; Repowise la prend pour une clé et répond 401 à tout.
if [ -z "${REPOWISE_API_KEY:-}" ]; then
  unset REPOWISE_API_KEY
fi

rm -rf /work/repo
mkdir -p /work/repo

python3 -c '
import shutil
shutil.copytree(
    "/target",
    "/work/repo",
    dirs_exist_ok=True,
    symlinks=True,
    ignore=shutil.ignore_patterns(
        "node_modules",
        "target",
        "bin",
        "obj",
        ".venv",
        "venv",
        "dist",
        "build",
        ".repowise",
        "audit-output",
        "__pycache__",
    ),
)
'

if [ ! -d /work/repo/.git ]; then
  git -C /work/repo init -q
  git -C /work/repo config user.email "repowise-sidecar@local"
  git -C /work/repo config user.name "Repowise Sidecar"
  git -C /work/repo add -A
  git -C /work/repo commit -q --allow-empty -m "snapshot"
fi

cd /work/repo
repowise init --yes --no-prose --no-editor-setup

exec repowise mcp /work/repo \
  --transport streamable-http \
  --host "${REPOWISE_HOST:-0.0.0.0}" \
  --port "${REPOWISE_PORT:-7338}" \
  --tools "${REPOWISE_MCP_TOOLS:-standard,+get_dependency_path,+get_execution_flows}"
