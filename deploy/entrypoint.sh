#!/bin/sh
# Container entrypoint: refuse to expose an open studio by accident.
set -eu

if [ -z "${WANGP_API_KEY:-}" ] && [ "${WANGP_ALLOW_OPEN:-0}" != "1" ]; then
  echo "antwan: refusing to start without WANGP_API_KEY." >&2
  echo "antwan: set WANGP_API_KEY to a long random string (recommended)," >&2
  echo "antwan: or WANGP_ALLOW_OPEN=1 only on a private network." >&2
  exit 1
fi

mode="${WANGP_MODE:-colab}"
if [ "$mode" = "colab" ] && [ -z "${WANGP_COLAB_URL:-}" ]; then
  echo "antwan: WANGP_MODE=colab but WANGP_COLAB_URL is empty; generation will fail until it is set." >&2
  echo "antwan: (you can also save the bridge URL from the Setup page)" >&2
fi
if [ "$mode" = "live" ]; then
  echo "antwan: WANGP_MODE=live is CPU-only processing, not AI generation." >&2
fi

exec "$@"
