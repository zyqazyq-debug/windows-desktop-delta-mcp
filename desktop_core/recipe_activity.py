"""In-memory progress for the GUI and recording boundaries for the selected application."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic


def lock_name(app_id):
    return "Local\\WindowsDesktopDelta.Recipes." + app_id


def notify_recording(app_id):
    """A short replay can start and finish between two foreground samples."""
    import win32event

    event = win32event.CreateEvent(None, False, False, lock_name(app_id) + ".activity")
    try:
        win32event.SetEvent(event)
    finally:
        event.Close()


class RecordingBoundary:
    """Separate human demonstrations from recipe replay, including a different local MCP process."""

    def __init__(self, app_id):
        import win32event

        self.name = lock_name(app_id)
        self.signal = win32event.CreateEvent(None, False, False, self.name + ".activity")
        self.until = 0.0

    def close(self):
        self.signal.Close()

    def skip_sample(self):
        import pywintypes
        import win32con
        import win32event

        # Probe existence only. Taking the mutex here would make a user action spuriously busy.
        try:
            current = win32event.OpenMutex(win32con.SYNCHRONIZE, False, self.name)
        except pywintypes.error as exc:
            active = exc.winerror != 2  # ERROR_FILE_NOT_FOUND
        else:
            current.Close()
            active = True
        signalled = win32event.WaitForSingleObject(self.signal, 0) == 0
        now = monotonic()
        if signalled or active:
            self.until = now + 0.5
        return now < self.until


class RecipeActivity:
    def __init__(self, stop_event):
        self.stop_event = stop_event
        self._lock = Lock()
        self._active = {}

    @contextmanager
    def track(self):
        key = object()

        def progress(step):
            with self._lock:
                self._active[key] = step

        progress(0)
        try:
            yield progress
        finally:
            with self._lock:
                self._active.pop(key, None)

    def snapshot(self):
        with self._lock:
            return len(self._active), next(iter(self._active.values()), 0)
