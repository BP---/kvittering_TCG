"""
What the Pi's own screen should show right now.

The receipt/print code calls `screen.show(...)`; the kiosk page at /screen
polls the current state and renders it on top of the camera preview.
"""

import threading
import time
from typing import Any, Dict, Optional

# kind: "idle" | "busy" | "countdown" | "ok" | "error" | "result"


class ScreenState:
    def __init__(self):
        self._lock = threading.Lock()
        self._kind = "idle"
        self._message = ""
        self._data: Dict[str, Any] = {}
        self._expires_at: Optional[float] = None
        self._version = 0

    def show(self, kind: str, message: str = "",
             hold: Optional[float] = None, **data: Any) -> None:
        """
        Show a message. With `hold`, it reverts to idle after that many
        seconds; without, it stays until the next call.
        """
        with self._lock:
            self._kind = kind
            self._message = message
            self._data = data
            self._expires_at = time.monotonic() + hold if hold else None
            self._version += 1

    def clear(self) -> None:
        self.show("idle")

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            if self._expires_at and time.monotonic() > self._expires_at:
                self._kind, self._message, self._data = "idle", "", {}
                self._expires_at = None
                self._version += 1
            return {
                "kind": self._kind,
                "message": self._message,
                "data": self._data,
                "version": self._version,
            }


screen = ScreenState()
