#!/usr/bin/env bash
# Coaching Management Portal — PythonAnywhere Setup Script
# Run inside a PythonAnywhere Bash console from the repository root:
#   bash scripts/pythonanywhere_setup.sh
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${HOME}/.virtualenvs/cmp-venv"
PYTHON_BIN="$(command -v python3.11 || command -v python3.10 || command -v python3)"

echo "==> Repo:   ${REPO_DIR}"
echo "==> Python: ${PYTHON_BIN} ($("${PYTHON_BIN}" --version))"
echo "==> Venv:   ${VENV_DIR}"

if [ ! -d "${VENV_DIR}" ]; then
  mkdir -p "${HOME}/.virtualenvs"
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

source "${VENV_DIR}/bin/activate"
python -m pip install --upgrade pip
pip install -r "${REPO_DIR}/requirements.txt"

cd "${REPO_DIR}"

if [ ! -f "${REPO_DIR}/.env" ] && [ -f "${REPO_DIR}/.env.example" ]; then
  cp "${REPO_DIR}/.env.example" "${REPO_DIR}/.env"
  SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
  ENCKEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
  sed -i "s|^FLASK_SECRET_KEY=.*|FLASK_SECRET_KEY=${SECRET}|" "${REPO_DIR}/.env" || true
  sed -i "s|^AS_DATA_ENCRYPTION_KEY=.*|AS_DATA_ENCRYPTION_KEY=${ENCKEY}|" "${REPO_DIR}/.env" || true
  echo "==> Created .env from .env.example with fresh cryptographic keys."
fi

mkdir -p "${REPO_DIR}/storage/private_docs" "${REPO_DIR}/storage/private_photos" "${REPO_DIR}/storage/logs" "${REPO_DIR}/storage/backups" "${REPO_DIR}/storage/exam_media" "${REPO_DIR}/storage/office_receipts"

AS_ENV=production python - <<'PY'
from app.database.schema import init_db
from exam_system.database.migrations import init_exam_db
init_db()
init_exam_db()
import wsgi
assert callable(wsgi.application)
print("==> Databases initialized and wsgi.application verified OK!")
PY

echo ""
echo "=============================================================="
echo "PythonAnywhere Web Tab Configuration:"
echo "  Source code:       ${REPO_DIR}"
echo "  Working directory: ${REPO_DIR}"
echo "  Virtualenv:        ${VENV_DIR}"
echo "  Static files URL:  /static/  ->  ${REPO_DIR}/app/static"
echo "  Force HTTPS:       ON"
echo ""
echo "WSGI file contents:"
echo "  import sys"
echo "  path = '${REPO_DIR}'"
echo "  if path not in sys.path:"
echo "      sys.path.insert(0, path)"
echo "  from wsgi import application"
echo "=============================================================="
echo "Click Reload in the PythonAnywhere Web tab to launch!"
