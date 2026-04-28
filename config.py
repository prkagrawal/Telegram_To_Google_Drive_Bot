"""Configuration loaded from .env."""
import os
from dotenv import load_dotenv

load_dotenv()

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
SESSION_NAME = os.getenv("SESSION_NAME", "tg_drive")
CONTROL_CHAT = os.getenv("CONTROL_CHAT", "me")

STATE_FILE = os.getenv("STATE_FILE", "./state.json")

GDRIVE_CREDENTIALS = os.getenv("GDRIVE_CREDENTIALS", "./credentials.json")
GDRIVE_TOKEN = os.getenv("GDRIVE_TOKEN", "./token.json")

if not API_ID or not API_HASH:
    raise RuntimeError(
        "API_ID / API_HASH missing. Copy .env.example to .env and fill them in "
        "(get them from https://my.telegram.org/apps)."
    )
