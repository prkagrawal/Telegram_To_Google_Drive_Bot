"""Tiny JSON-backed state store."""
import json
import os
import threading


class State:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self.data = {
            "folder_id": None,
            "folder_name": None,
            "scanned_chat": None,
            "scanned": [],   # list of {chat, msg_id, name, size, date}
            "selected": [],  # list of indices into "scanned"
            "uploaded_msg_ids": [],  # remember already-uploaded messages
        }
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                self.data.update(loaded)
            except Exception:
                pass

    def save(self):
        with self._lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, default=str)
            os.replace(tmp, self.path)
