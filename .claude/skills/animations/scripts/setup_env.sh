#!/usr/bin/env bash
# Build the throwaway render environment the brand video tools need.
#
#   setup_env.sh <dir>     -> <dir>/venv (numpy, opencv, pillow, fonttools)
#                             <dir>/fonts/plex-{sans,mono}-latin-<weight>.ttf
#
# None of this is a repo dependency on purpose: put <dir> in the session scratchpad.
# Pillow cannot read woff2, so the brand's Plex woff2 files are converted to ttf here.
set -euo pipefail

DIR="${1:?usage: setup_env.sh <dir>}"
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
WOFF="$REPO/brand/motion/fonts"

mkdir -p "$DIR/fonts"
if [ ! -x "$DIR/venv/bin/python" ]; then
  uv venv -q "$DIR/venv" --python 3.12
  uv pip install -q --python "$DIR/venv/bin/python" \
    numpy pillow opencv-python-headless fonttools brotli
fi

for w in "$WOFF"/ibm-plex-*-latin-*-normal.woff2; do
  n="$(basename "$w" .woff2)"; n="${n#ibm-}"; n="${n%-normal}"   # plex-sans-latin-500
  [ -f "$DIR/fonts/$n.ttf" ] && continue
  "$DIR/venv/bin/python" -c \
    "import sys; from fontTools.ttLib import TTFont; f=TTFont(sys.argv[1]); f.flavor=None; f.save(sys.argv[2])" \
    "$w" "$DIR/fonts/$n.ttf"
done

echo "python: $DIR/venv/bin/python"
echo "FONTS=$DIR/fonts  ($(ls "$DIR/fonts" | tr '\n' ' '))"
