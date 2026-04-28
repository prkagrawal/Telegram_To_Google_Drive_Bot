# 📤 Telegram → Google Drive Uploader

A self-hosted Python tool that **streams** videos from any Telegram channel/chat
you're a member of straight into your Google Drive — **no temp files on disk**.
Live progress percentage, bulk selection, resumable per-file tracking, and
built for **150+ videos** in one batch.

> It runs as a **Pyrogram userbot** — i.e. you log in with **your own Telegram
> account**, not a bot token. This is required because Telegram Bot API can't
> download files larger than ~50 MB. With a user account you get the normal
> ~2 GB-per-file limit (4 GB for Premium accounts).
>
> You control it by sending commands to your own **Saved Messages**.

---

## ✨ Features

- 🔄 **True streaming**: Telegram chunk → 8 MiB memory buffer → Google Drive resumable PUT. Nothing is written to disk.
- ⬇️ Handles large videos (~2 GB / 4 GB Premium) from any channel you're in
- ☁️ Resumable Google Drive uploads (8 MiB chunks, transient-error retries)
- 📊 Live progress bar + speed + ETA, edited in place every ~3 s
- 🗂 Bulk selection: `select_all`, `select_range 1 50`, individual toggles
- 🧠 Remembers already-uploaded message ids — re-runs skip them
- 📁 Auto-creates the destination Drive folder by name
- 🛑 `/cancel` between files, `/status` anytime
- 🪶 Tiny: ~600 lines of Python, JSON state file, no database

---

## 📋 Prerequisites

- **Python 3.10+**
- A **Telegram account** that is already a member of the channel you want to copy from
- A **Google account** with Drive
- ~No meaningful disk space needed~ — chunks live in RAM (~8 MiB peak per file)

---

## 🚀 Setup (one-time)

### 1. Clone & install

```bash
git clone <this-repo> telegramToGoogleDrive
cd telegramToGoogleDrive
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Get Telegram API credentials

1. Open <https://my.telegram.org/apps> and log in with your phone number.
2. Click **API development tools** and create an app (any name, any platform).
3. Copy the **`api_id`** and **`api_hash`**.

### 3. Create a Google Cloud OAuth client

1. Go to <https://console.cloud.google.com/> → create (or pick) a project.
2. **APIs & Services → Library** → enable **Google Drive API**.
3. **APIs & Services → OAuth consent screen** → choose **External**, fill in the
   minimum fields, add **your own Google account as a Test user**.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Desktop app**
   - Download the JSON.
5. Save it in this project as **`credentials.json`**.

> Scope used: `https://www.googleapis.com/auth/drive.file` — the app can only
> see/modify files **it itself created**, not your whole Drive.

### 4. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in `API_ID` and `API_HASH`. Leave the rest as-is for a default setup.

### 5. Authenticate Google Drive (once)

```bash
python auth_drive.py
```

A browser window opens → log in → grant access. A `token.json` file is created.
*(If your server has no browser, run this on your laptop and copy `token.json` over.)*

### 6. Start the userbot

```bash
python bot.py
```

The first run will ask for your **phone number → login code → 2FA password**
(if you have one). After that, a `tg_drive.session` file caches the login.

---

## 💬 Usage

Open Telegram → **Saved Messages** (chat with yourself) → send commands.

### Quick start: upload everything from a channel

```
/folder MyChannelBackup
/upload_all @somechannel
```

That scans **all** messages of `@somechannel` for videos, selects them all,
and uploads to a Drive folder named `MyChannelBackup` (created if needed).

### Don’t know the @username? Use a forward

Many channels have no public username, or you only know the channel’s display name.

1. In Telegram, open the channel → long-press any message → **Forward** → send to **Saved Messages**.
2. **Reply** to that forwarded message in Saved Messages and type:
   ```
   /scan
   ```
   or
   ```
   /upload_all
   ```
3. (Optional) `/resolve` on the forward just prints the chat id.

> Doesn’t work if the channel has **“Restrict forwarding”** turned on — the
> forward strips its source. In that case ask a member for the channel’s
> numeric id or invite link.

### More controlled flow

```
/folder MyChannelBackup            # set destination
/scan @somechannel                  # default = scan ALL messages
/scan @somechannel 2000             # or cap to last 2000 messages
/list                              # see page 1
/list 2                            # next page
/select_range 1 50                 # pick the first 50
/select 53 57 60                   # toggle a few extra
/selected                          # preview before launch
/upload                            # go!
```

While uploading, the same status message keeps editing with a live bar:

```
[12/50] 🔄 Streaming TG → Drive
my_episode_12.mp4
████████░░░░░░░░░░░░  42.3%
312.4 MB / 738.0 MB  •  18.1 MB/s  •  ETA 23s
```

### Full command reference

| Command | What it does |
| --- | --- |
| `/help` | Show help |
| `/status` | Drive auth, current folder, queue size, busy state |
| `/folder <name\|id>` | Set destination folder. Plain name → created if missing. Long token → used as Drive folder id directly. |
| `/scan <chat> [limit]` | Scan a chat for videos. `<chat>` = `@username`, invite link, numeric id, **or** reply to a forwarded message and omit `<chat>`. `[limit]` is the number of *messages* to inspect (not videos). **Default = all** — use `0` or `all` for unlimited. |
| `/resolve` | Reply to a forwarded message to print its source chat id |
| `/list [page]` | Paginated list (25/page). 🟢 = already uploaded, ✅ = selected, ▫️ = not selected |
| `/select_all` | Select every scanned video |
| `/select_none` | Clear selection |
| `/select_range <a> <b>` | Select items #a to #b (1-based, inclusive) |
| `/select <#> [<#>...]` | Toggle individual items |
| `/skip_uploaded` | Drop already-uploaded ids from the current selection |
| `/selected` | Preview current selection (size + first 30 names) |
| `/upload` | Upload current selection |
| `/upload_all <chat> [limit]` | Scan + select_all + upload. Same `<chat>`/forward rules as `/scan`. |
| `/cancel` | Stop after the current file finishes |
| `/reset` | Clear scan + selection (keeps Drive auth and remembered uploaded ids) |

### Tips for 150+ videos

- `/scan @yourchannel` with **no limit** walks the whole channel — fast (just metadata).
- `[limit]` is **messages, not videos**: a channel with 800 videos mixed with text posts may need `limit` ~1500 if you want to cap it.
- Then `/select_all` and `/upload`. Walk away.
- If the run is interrupted, just `/scan` again, then `/skip_uploaded`, then
  `/upload` — already-finished files are skipped automatically.
- Google Drive caps a single account at **~750 GB uploads / day** for free
  accounts. For more, split into days or use a paid Workspace.

### How files are named in Drive

Telegram’s `Video` object has **no filename** — only files sent as a *Document* do.
So names are picked in this order:

1. **First line of the message caption** (sanitised for filesystem).
2. The **original filename**, if the video was sent as a document.
3. Fallback: `video_<msg_id>`.

The **Telegram message id is appended** so files with identical captions
(“Episode 1”, “Episode 1”, …) don’t collide. Extension comes from the original
filename if any, otherwise from the mime type (`video/mp4` → `.mp4`,
`video/x-matroska` → `.mkv`, etc.).

Example: a post captioned `Lecture 12 — Polity` with msg id `4587` becomes
`Lecture 12 — Polity_4587.mp4`.
---

## 🔒 What stays on disk

| File | Purpose | Sensitive? |
| --- | --- | --- |
| `credentials.json` | Google OAuth client | yes |
| `token.json` | Google OAuth user token | yes |
| `tg_drive.session` | Pyrogram Telegram session | **very** |
| `state.json` | scanned list, selection, uploaded-ids | medium |

`.gitignore` already excludes all of these.

> No `downloads/` folder — video bytes flow directly from Telegram’s API
> response into the Drive resumable-upload PUT. Peak memory per concurrent
> upload is ~8 MiB (the chunk buffer), regardless of file size.

---

## 🧯 Troubleshooting

- **`API_ID / API_HASH missing`** — copy `.env.example` → `.env` and fill them in.
- **`Drive not authenticated`** — run `python auth_drive.py` once.
- **`Cannot access chat`** — your account must be a **member** of that channel
  (private channels need an invite link or being added).
- **Upload stuck at 0%** — check that the OAuth scope you granted is `drive.file`
  and that your Google account is added as a **Test user** on the consent screen.
- **`PEER_FLOOD` / `FloodWait`** — Telegram is rate-limiting. Wait the seconds
  it tells you and try again. For huge channels, do batches of ~50.
- **Re-login** — delete `tg_drive.session` and start `bot.py` again.

---

## 🧱 Project layout

```
telegramToGoogleDrive/
├── bot.py              # Telegram userbot + command handlers + streaming pipeline
├── drive.py            # Google Drive client (resumable session + chunk PUT)
├── auth_drive.py       # one-time Google OAuth helper
├── state.py            # JSON-backed state store
├── config.py           # .env loader
├── requirements.txt
├── .env.example
└── README.md
```

---

## ⚠️ Disclaimer

This is a **userbot**: it runs under your own Telegram account. Telegram
permits this, but obviously don't use it for spam or scraping channels you
shouldn't have access to. You're responsible for staying within Telegram's ToS
and Google Drive's quota policies.
