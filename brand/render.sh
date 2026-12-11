#!/usr/bin/env bash
# Renders src/*.html to PNG at exact sizes with headless Chrome. Usage: python make.py && ./render.sh
set -e
cd "$(dirname "$0")"
C="${CHROME:-/c/Program Files/Google/Chrome/Application/chrome.exe}"
here=$(pwd -W 2>/dev/null || pwd)
for spec in "avatar-light 1024 1024" "avatar-dark 1024 1024" "twitter-header-light 1500 500" "twitter-header-dark 1500 500" \
            "patreon-cover-light 1600 400" "patreon-cover-dark 1600 400"; do
  set -- $spec
  "$C" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1 --virtual-time-budget=2000 \
    --window-size=$2,$3 --screenshot="$here/$1.png" "file:///$here/src/$1.html" >/dev/null 2>&1
done
ls -la *.png
