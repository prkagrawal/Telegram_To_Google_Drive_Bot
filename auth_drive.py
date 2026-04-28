"""One-time Google Drive OAuth helper.

Run this once on a machine with a browser to produce token.json.
If your server is headless, run it locally and copy token.json over.
"""
import os
from google_auth_oauthlib.flow import InstalledAppFlow
from config import GDRIVE_CREDENTIALS, GDRIVE_TOKEN

SCOPES = ["https://www.googleapis.com/auth/drive.file"]


def main():
    if not os.path.exists(GDRIVE_CREDENTIALS):
        raise SystemExit(
            f"Missing {GDRIVE_CREDENTIALS}. Download an OAuth client (Desktop app) "
            "from Google Cloud Console and save it there."
        )
    flow = InstalledAppFlow.from_client_secrets_file(GDRIVE_CREDENTIALS, SCOPES)
    creds = flow.run_local_server(port=0)
    with open(GDRIVE_TOKEN, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    print(f"OK — token saved to {GDRIVE_TOKEN}")


if __name__ == "__main__":
    main()
