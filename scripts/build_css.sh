#!/usr/bin/env bash
# Compile web/static/css/tailwind.src.css -> web/static/css/app.css using the Tailwind
# standalone CLI (no Node). app.css is committed; CI re-runs this and fails on a diff.
# Run after changing Tailwind classes in any template.
set -euo pipefail

TAILWIND_VERSION="v3.4.17"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="$REPO_ROOT/.bin"

case "$(uname -s)" in
  Linux*)   os="linux" ;;
  Darwin*)  os="macos" ;;
  MINGW*|MSYS*|CYGWIN*) os="windows" ;;
  *) echo "build_css.sh: unsupported OS $(uname -s)" >&2; exit 1 ;;
esac

case "$(uname -m)" in
  x86_64|amd64) arch="x64" ;;
  arm64|aarch64) arch="arm64" ;;
  *) echo "build_css.sh: unsupported arch $(uname -m)" >&2; exit 1 ;;
esac

asset="tailwindcss-${os}-${arch}"
[ "$os" = "windows" ] && asset="${asset}.exe"
bin="$BIN_DIR/${asset}"

if [ ! -x "$bin" ]; then
  echo "build_css.sh: downloading Tailwind CLI ${TAILWIND_VERSION} (${asset})"
  mkdir -p "$BIN_DIR"
  url="https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/${asset}"
  curl -fsSL "$url" -o "$bin"
  chmod +x "$bin"
fi

"$bin" \
  --config "$REPO_ROOT/tailwind.config.js" \
  --input "$REPO_ROOT/web/static/css/tailwind.src.css" \
  --output "$REPO_ROOT/web/static/css/app.css" \
  --minify

echo "build_css.sh: wrote web/static/css/app.css"
