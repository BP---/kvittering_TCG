#!/usr/bin/env bash
# Opens the Pi's screen page (/screen) fullscreen in Chromium.
# Waits for webapp.py to be up first, so the browser never shows an error page.
#
# Usage: ./kiosk.sh [port]   (default port 8000)

PORT="${1:-8000}"
URL="http://localhost:${PORT}/screen"

until curl -s -o /dev/null "http://localhost:${PORT}/api/camera"; do
    echo "Waiting for web server on port ${PORT}..."
    sleep 1
done

# Raspberry Pi OS Bookworm ships "chromium-browser", Trixie ships "chromium"
BROWSER="$(command -v chromium-browser || command -v chromium)"

exec "$BROWSER" \
    --kiosk \
    --noerrdialogs \
    --disable-infobars \
    --disable-session-crashed-bubble \
    --incognito \
    --check-for-update-interval=31536000 \
    "$URL"
