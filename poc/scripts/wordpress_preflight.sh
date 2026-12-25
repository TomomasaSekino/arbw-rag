#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to preflight WordPress access on unexpected host: $(hostname)" >&2
  exit 1
fi

runtime_file=/opt/arbw-poc/runtime.env
if [[ ! -f "$runtime_file" ]]; then
  echo "Runtime configuration is missing" >&2
  exit 1
fi

set -a
source "$runtime_file"
set +a
source /opt/arbw-poc/poc/scripts/runtime_config.sh

arbw_require_runtime_config
arbw_effective_config_id >/dev/null

if [[ -z "${ARBW_WORDPRESS_BASE_URL:-}" ]]; then
  echo "ARBW_WORDPRESS_BASE_URL is not set in the arbw-poc runtime configuration" >&2
  exit 1
fi
case "$ARBW_WORDPRESS_BASE_URL" in
  https://*) ;;
  *)
    echo "ARBW_WORDPRESS_BASE_URL must use https (value redacted)" >&2
    exit 1
    ;;
esac
echo "ARBW_WORDPRESS_BASE_URL=configured"

username_state=0
password_state=0
if [[ -n "${ARBW_WORDPRESS_USERNAME:-}" ]]; then
  username_state=1
fi
if [[ -n "${ARBW_WORDPRESS_APP_PASSWORD:-}" ]]; then
  password_state=1
fi
if [[ "$username_state" -ne "$password_state" ]]; then
  echo "WordPress credentials are partially configured; set both or neither" >&2
  exit 1
fi
if [[ "$username_state" -eq 1 ]]; then
  echo "ARBW_WORDPRESS_CREDENTIALS=configured"
else
  echo "ARBW_WORDPRESS_CREDENTIALS=not configured"
fi
echo "WordPress read-only preflight passed (values redacted)"
