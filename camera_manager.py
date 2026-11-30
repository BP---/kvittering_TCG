"""
Shared Pi camera access for the web server.

The camera runs while at least one "user" holds it:
  - the live preview (toggled from the web app), and/or
  - a photo capture in progress (the receipt flow).

While running, a background thread grabs frames continuously. Those frames
feed the MJPEG stream shown on the Pi's screen (and in the web app), and
the receipt photo is taken from the same stream, so what you see in the
preview is exactly what gets printed.
"""

import io
import threading
import time
from typing import Callable, Iterator, Optional

try:
    from picamera2 import Picamera2
    CAMERA_AVAILABLE = True
except ImportError as e:
    print(f"Camera module not available: {e}")
    CAMERA_AVAILABLE = False

# --- Configuration ---
# Frame width for preview and capture. The height follows the sensor's
# aspect ratio so the full field of view is used (no cropping). The printed
# image is only ~256 px wide, so this is plenty.
FRAME_WIDTH = 640
PREVIEW_FPS = 15
JPEG_QUALITY = 75
# Time for auto exposure / white balance to settle after the camera starts
WARMUP_SECONDS = 2.0
# Set to True if the camera is mounted upside down
ROTATE_180 = False

CAPTURE_FILENAME = "capture.jpg"


class CameraManager:
    def __init__(self):
        self._lock = threading.RLock()     # guards start/stop and user count
        self._users = 0
        self._preview_enabled = False
        self._picam2 = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._started_at = 0.0

        self._frame_cond = threading.Condition()
        self._frame_image = None           # latest PIL image
        self._frame_jpeg: Optional[bytes] = None
        self._frame_seq = 0

    # --- State ---------------------------------------------------------

    @property
    def available(self) -> bool:
        return CAMERA_AVAILABLE

    @property
    def running(self) -> bool:
        return self._picam2 is not None

    @property
    def preview_enabled(self) -> bool:
        return self._preview_enabled

    # --- Start / stop (reference counted) ------------------------------

    def _acquire(self) -> None:
        with self._lock:
            if self._users == 0:
                self._start()
            self._users += 1

    def _release(self) -> None:
        with self._lock:
            self._users = max(0, self._users - 1)
            if self._users == 0:
                self._stop()

    def _start(self) -> None:
        if not CAMERA_AVAILABLE:
            raise RuntimeError("Camera not available on this system.")
        print("Starting camera...")
        picam2 = None
        try:
            picam2 = Picamera2()
            sensor_w, sensor_h = picam2.sensor_resolution
            height = int(FRAME_WIDTH * sensor_h / sensor_w) // 2 * 2
            kwargs = {"main": {"size": (FRAME_WIDTH, height), "format": "RGB888"}}
            if ROTATE_180:
                from libcamera import Transform
                kwargs["transform"] = Transform(hflip=1, vflip=1)
            picam2.configure(picam2.create_preview_configuration(**kwargs))
            picam2.start()
        except Exception as e:
            if picam2 is not None:
                try:
                    picam2.close()
                except Exception:
                    pass
            raise RuntimeError(f"Could not start camera: {e}")

        self._picam2 = picam2
        self._started_at = time.monotonic()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._frame_loop,
                                        name="camera-frames", daemon=True)
        self._thread.start()

    def _stop(self) -> None:
        if self._picam2 is None:
            return
        print("Stopping camera...")
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
        try:
            self._picam2.stop()
            self._picam2.close()
        except Exception as e:
            print(f"Warning: Error during camera cleanup: {e}")
        self._picam2 = None
        with self._frame_cond:
            self._frame_image = None
            self._frame_jpeg = None
            self._frame_cond.notify_all()   # lets open streams end

    def _frame_loop(self) -> None:
        interval = 1.0 / PREVIEW_FPS
        picam2 = self._picam2
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                image = picam2.capture_image("main").convert("RGB")
                buf = io.BytesIO()
                image.save(buf, format="JPEG", quality=JPEG_QUALITY)
            except Exception as e:
                print(f"Camera frame error: {e}")
                self._stop_event.wait(0.5)
                continue
            with self._frame_cond:
                self._frame_image = image
                self._frame_jpeg = buf.getvalue()
                self._frame_seq += 1
                self._frame_cond.notify_all()
            self._stop_event.wait(max(0.0, interval - (time.monotonic() - t0)))

    # --- Public API ----------------------------------------------------

    def set_preview(self, enabled: bool) -> bool:
        """Turn the live preview on or off. Returns the new state."""
        with self._lock:
            if enabled and not self._preview_enabled:
                self._acquire()
                self._preview_enabled = True
            elif not enabled and self._preview_enabled:
                self._preview_enabled = False
                self._release()
            return self._preview_enabled

    def capture_photo(self, countdown: int = 3,
                      on_tick: Optional[Callable[[int], None]] = None):
        """
        Take a photo from the live stream (starting the camera if needed),
        after a countdown. Saves it to CAPTURE_FILENAME and returns a PIL image.
        """
        self._acquire()
        try:
            for remaining in range(countdown, 0, -1):
                if on_tick:
                    on_tick(remaining)
                time.sleep(1)
            # Make sure exposure has settled if the camera just started
            settle = self._started_at + WARMUP_SECONDS - time.monotonic()
            if settle > 0:
                time.sleep(settle)
            # Use a frame taken after the countdown, not a stale one
            with self._frame_cond:
                seq = self._frame_seq
                if not self._frame_cond.wait_for(
                        lambda: self._frame_seq > seq, timeout=5):
                    raise RuntimeError("Timed out waiting for a camera frame.")
                image = self._frame_image.copy()
        finally:
            self._release()

        image.save(CAPTURE_FILENAME)
        print(f"Picture saved as {CAPTURE_FILENAME}")
        return image

    def mjpeg_stream(self) -> Iterator[bytes]:
        """Yield multipart MJPEG chunks until the camera stops."""
        last_seq = -1
        while True:
            with self._frame_cond:
                self._frame_cond.wait_for(
                    lambda: self._frame_seq != last_seq or not self.running,
                    timeout=2)
                if not self.running:
                    return
                if self._frame_seq == last_seq or self._frame_jpeg is None:
                    continue
                jpeg = self._frame_jpeg
                last_seq = self._frame_seq
            yield (b"--frame\r\nContent-Type: image/jpeg\r\n"
                   b"Content-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n"
                   + jpeg + b"\r\n")

    def shutdown(self) -> None:
        with self._lock:
            self._preview_enabled = False
            self._users = 0
            self._stop()


camera = CameraManager()
