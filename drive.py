"""Google Drive client: OAuth + resumable streaming upload."""
import json
import os
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request, AuthorizedSession
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/drive.file"]

# Drive requires resumable chunks to be a multiple of 256 KiB (except the last).
CHUNK_MULTIPLE = 256 * 1024
DEFAULT_CHUNK = 8 * 1024 * 1024  # 8 MiB


class DriveClient:
    def __init__(self, creds_path: str, token_path: str):
        self.creds_path = creds_path
        self.token_path = token_path
        self.service = None
        self._session: AuthorizedSession | None = None

    # ---------- auth ----------------------------------------------------

    def is_authed(self) -> bool:
        return os.path.exists(self.token_path)

    def load(self):
        if not self.is_authed():
            raise RuntimeError(
                f"No Drive token at {self.token_path}. Run `python auth_drive.py` first."
            )
        creds = Credentials.from_authorized_user_file(self.token_path, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(self.token_path, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        self.service = build("drive", "v3", credentials=creds, cache_discovery=False)
        self._session = AuthorizedSession(creds)

    # ---------- folders -------------------------------------------------

    def find_or_create_folder(self, name: str, parent: str | None = None) -> str:
        safe = name.replace("'", "\\'")
        q = (
            "mimeType='application/vnd.google-apps.folder' "
            f"and name='{safe}' and trashed=false"
        )
        if parent:
            q += f" and '{parent}' in parents"
        r = self.service.files().list(
            q=q, fields="files(id,name)", pageSize=1,
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute()
        items = r.get("files", [])
        if items:
            return items[0]["id"]
        meta = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent:
            meta["parents"] = [parent]
        f = self.service.files().create(
            body=meta, fields="id", supportsAllDrives=True
        ).execute()
        return f["id"]

    def get_folder_meta(self, folder_id: str):
        return self.service.files().get(
            fileId=folder_id, fields="id,name", supportsAllDrives=True
        ).execute()

    # ---------- streaming upload ---------------------------------------

    def start_resumable_session(self, name: str, folder_id: str | None,
                                mime_type: str, total_size: int) -> str:
        """Initiate a resumable upload and return the session URI."""
        meta = {"name": name}
        if folder_id:
            meta["parents"] = [folder_id]
        url = (
            "https://www.googleapis.com/upload/drive/v3/files"
            "?uploadType=resumable&supportsAllDrives=true"
            "&fields=id,name,webViewLink,size"
        )
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": mime_type,
            "X-Upload-Content-Length": str(total_size),
        }
        r = self._session.post(url, headers=headers, data=json.dumps(meta), timeout=60)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Drive session init failed: {r.status_code} {r.text}")
        loc = r.headers.get("Location")
        if not loc:
            raise RuntimeError("Drive session init: no Location header")
        return loc

    def upload_chunk(self, session_uri: str, chunk: bytes,
                     offset: int, total_size: int):
        """PUT one chunk. Returns (done, response_json_or_None).

        `chunk` length must be a multiple of 256 KiB unless it's the final chunk.
        """
        end = offset + len(chunk) - 1
        headers = {
            "Content-Length": str(len(chunk)),
            "Content-Range": f"bytes {offset}-{end}/{total_size}",
        }
        last_exc = None
        for _ in range(5):
            try:
                r = self._session.put(session_uri, headers=headers, data=chunk, timeout=300)
            except Exception as e:
                last_exc = e
                continue
            if r.status_code in (200, 201):
                try:
                    return True, r.json()
                except Exception:
                    return True, {}
            if r.status_code == 308:
                return False, None
            if r.status_code in (500, 502, 503, 504):
                last_exc = RuntimeError(f"{r.status_code} {r.text[:200]}")
                continue
            raise RuntimeError(f"Chunk PUT failed: {r.status_code} {r.text[:300]}")
        raise RuntimeError(f"Chunk PUT failed after retries: {last_exc}")
