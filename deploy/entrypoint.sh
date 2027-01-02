#!/bin/sh
# Container entrypoint: refuse to expose an open studio by accident.
set -eu

if [ -z "${WANGP_API_KEY:-}" ] && [ "${WANGP_ALLOW_OPEN:-0}" != "1" ]; then
  echo "antwan: refusing to start without WANGP_API_KEY." >&2
  echo "antwan: set WANGP_API_KEY to a long random string (recommended)," >&2
  echo "antwan: or WANGP_ALLOW_OPEN=1 only on a private network." >&2
  exit 1
fi

# SaaS mode signs user tokens with ANTWAN_AUTH_SECRET (falling back to
# WANGP_API_KEY). Refuse to run it with neither: the dev-constant fallback
# would let anyone forge tokens.
case "$(printf %s "${ANTWAN_REQUIRE_AUTH:-}" | tr '[:upper:]' '[:lower:]')" in
  1|true|yes|on) require_auth=1 ;;
  *) require_auth=0 ;;
esac
if [ "$require_auth" = "1" ] && [ -z "${ANTWAN_AUTH_SECRET:-}" ] && [ -z "${WANGP_API_KEY:-}" ]; then
  echo "antwan: refusing to start with ANTWAN_REQUIRE_AUTH=1 but no ANTWAN_AUTH_SECRET or WANGP_API_KEY." >&2
  echo "antwan: set ANTWAN_AUTH_SECRET to a long random string (rotating it signs everyone out)." >&2
  exit 1
fi

mode="${WANGP_MODE:-colab}"
if [ "$mode" = "colab" ] && [ -z "${WANGP_COLAB_URL:-}" ]; then
  echo "antwan: WANGP_MODE=colab but WANGP_COLAB_URL is empty; generation will fail until it is set." >&2
  echo "antwan: (you can also save the bridge URL from the Setup page)" >&2
fi

exec "$@"
