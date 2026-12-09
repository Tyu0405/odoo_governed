#!/bin/sh
# Entrypoint service mcp: migrate schema roi serve.
# - co DATABASE_URL -> `odoo-gov migrate` (idempotent); migrate loi -> exit,
#   docker restart policy retry (fail-closed, khong serve khi schema thieu).
# - khong co DATABASE_URL -> chay in-memory (dev), bo qua migrate.
set -eu

if [ -n "${DATABASE_URL:-}" ]; then
  echo "[entrypoint] odoo-gov migrate ..." >&2
  odoo-gov migrate
fi

exec odoo-gov serve --transport "${MCP_TRANSPORT:-streamable-http}"
