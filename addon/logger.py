# addon/logger.py
import os
import queue
import threading
from collections import deque
from datetime import datetime

_MAX_LOG_LINES = 5000
_MAX_LOG_BYTES = 5 * 1024 * 1024
_MAX_QUEUE_ITEMS = 10000


class CompanionLogger:
    def __init__(self):
        self.logs = deque(maxlen=_MAX_LOG_LINES)
        self._logs_lock = threading.Lock()
        self._callbacks = []
        self._callbacks_lock = threading.Lock()

        self.log_file_path = os.path.join(os.path.dirname(__file__), "companion.log")
        self.log_queue = queue.Queue(maxsize=_MAX_QUEUE_ITEMS)

        self.log_thread = threading.Thread(target=self._log_worker, daemon=True)
        self.log_thread.start()

    def _enqueue(self, item, priority=False):
        try:
            self.log_queue.put_nowait(item)
        except queue.Full:
            if not priority:
                return
            try:
                self.log_queue.get_nowait()
                self.log_queue.task_done()
            except queue.Empty:
                pass
            try:
                self.log_queue.put_nowait(item)
            except queue.Full:
                pass

    def _log_worker(self):
        # Truncate on startup, but never die if that fails (locked file,
        # read-only dir): keep consuming so the queue cannot grow unbounded.
        try:
            with open(self.log_file_path, "w", encoding="utf-8") as f:
                f.write("")
        except Exception as e:
            try:
                print(f"[Companion] Failed to truncate log file on startup: {e}")
            except Exception:
                pass

        while True:
            line = self.log_queue.get()
            try:
                if line == "__CLEAR__":
                    with open(self.log_file_path, "w", encoding="utf-8") as f:
                        f.write("")
                else:
                    try:
                        if os.path.getsize(self.log_file_path) > _MAX_LOG_BYTES:
                            with open(self.log_file_path, "w", encoding="utf-8") as f:
                                f.write(line + "\n")
                        else:
                            with open(self.log_file_path, "a", encoding="utf-8") as f:
                                f.write(line + "\n")
                    except OSError:
                        with open(self.log_file_path, "a", encoding="utf-8") as f:
                            f.write(line + "\n")
            except Exception as e:
                try:
                    print(f"[Companion] Log file write error: {e}")
                except Exception:
                    pass
            finally:
                self.log_queue.task_done()

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        log_line = f"[{timestamp}] {message}"
        with self._logs_lock:
            self.logs.append(log_line)
        try:
            print(log_line)
        except Exception:
            # e.g. UnicodeEncodeError on cp1252 consoles must never raise
            # into the caller (many call sites are not in try blocks).
            pass

        self._enqueue(log_line)

        with self._callbacks_lock:
            callbacks = list(self._callbacks)
        for cb in callbacks:
            try:
                cb(log_line)
            except Exception:
                pass

    def get_logs(self):
        with self._logs_lock:
            snapshot = list(self.logs)
        return "\n".join(snapshot)

    def get_recent_logs(self, count=200):
        if count is None or count <= 0:
            return ""
        with self._logs_lock:
            snapshot = list(self.logs)[-count:]
        return "\n".join(snapshot)

    def clear(self):
        with self._logs_lock:
            self.logs.clear()
        self._enqueue("__CLEAR__", priority=True)

        with self._callbacks_lock:
            callbacks = list(self._callbacks)
        for cb in callbacks:
            try:
                cb("")
            except Exception:
                pass

    def register_callback(self, cb):
        with self._callbacks_lock:
            if cb not in self._callbacks:
                self._callbacks.append(cb)

    def unregister_callback(self, cb):
        with self._callbacks_lock:
            if cb in self._callbacks:
                self._callbacks.remove(cb)


companion_logger = CompanionLogger()
