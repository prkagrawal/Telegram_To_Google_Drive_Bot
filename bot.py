"""Telegram → Google Drive userbot.

Log in with your own Telegram account (not a bot token) so we can download
large files (>50 MB) from any channel you're a member of.

Send commands to your **Saved Messages** (or any chat configured via
CONTROL_CHAT in .env). All replies appear there too.
"""
import asyncio
import time
import traceback

from pyrogram import Client, filters
from pyrogram.types import Message

from config import (
    API_ID, API_HASH, SESSION_NAME, CONTROL_CHAT,
    STATE_FILE,
    GDRIVE_CREDENTIALS, GDRIVE_TOKEN,
)
from drive import DriveClient, DEFAULT_CHUNK
from state import State

app = Client(SESSION_NAME, api_id=API_ID, api_hash=API_HASH)
state = State(STATE_FILE)
drive = DriveClient(GDRIVE_CREDENTIALS, GDRIVE_TOKEN)

cancel_flag = {"cancel": False}
busy = {"running": False}


# ---------- helpers ---------------------------------------------------------

def fmt_size(n: float) -> str:
    n = float(n or 0)
    for u in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


def fmt_eta(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def progress_bar(pct: float, width: int = 20) -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(width * pct / 100)
    return "█" * filled + "░" * (width - filled)


def is_control_chat(_, __, m: Message) -> bool:
    """Only react to messages in the configured control chat."""
    if CONTROL_CHAT in ("me", "self"):
        # Saved Messages: from_user.is_self and chat == self
        return bool(m.from_user and m.from_user.is_self) and m.chat.id == m.from_user.id
    target = CONTROL_CHAT
    try:
        target_id = int(target)
        return m.chat.id == target_id
    except ValueError:
        return (m.chat.username or "").lower() == target.lstrip("@").lower()


control = filters.create(is_control_chat)


def ensure_drive() -> str | None:
    if not drive.is_authed():
        return "Drive not authenticated. Run `python auth_drive.py` first."
    if drive.service is None:
        try:
            drive.load()
        except Exception as e:
            return f"Drive load failed: {e}"
    return None


HELP = """**📤 Telegram → Google Drive Uploader**

**Setup**
1. `/folder <name|id>` — set/create the destination Drive folder.

**Pick videos**
• `/scan <chat> [limit]` — scan a chat for videos.
   `<chat>` = `@username`, invite link, or numeric id.
   `[limit]` = how many *messages* to inspect (not videos).
   **Default = all** (whole chat history). Use `0` or `all` for unlimited.
• **No @username?** Forward any message from the channel to Saved Messages,
   then **reply** to it with `/scan [limit]`. Same trick works for `/upload_all`.
• `/resolve` — reply to a forwarded message to learn its source chat id.
• `/list [page]` — show scanned videos (25 per page).
• `/select_all` — select every scanned video.
• `/select_none` — clear selection.
• `/select_range <from> <to>` — select items #from..#to (1-based, inclusive).
• `/select <#> [<#>...]` — toggle individual items.
• `/skip_uploaded` — deselect videos already uploaded earlier.
• `/selected` — preview current selection.

**Upload**
• `/upload` — upload current selection.
• `/upload_all <chat> [limit]` — scan + select all + upload, in one go.
• `/cancel` — stop after the current file.
• `/status` — show queue / Drive / folder info.
• `/reset` — wipe scanned list & selection (keeps Drive auth).
• `/help` — this message.

**Notes**
• Files are downloaded to `./downloads/` and deleted after successful upload.
• Already-uploaded message ids are remembered, so reruns can skip them.
• Free Google Drive accounts are capped at ~750 GB / day uploads.
"""


# ---------- basic commands --------------------------------------------------

@app.on_message(control & filters.command(["start", "help"]))
async def cmd_help(_, m: Message):
    await m.reply(HELP, disable_web_page_preview=True)


@app.on_message(control & filters.command("status"))
async def cmd_status(_, m: Message):
    d = state.data
    err = ensure_drive()
    txt = (
        f"**Drive auth:** {'✅' if not err else '❌ ' + err}\n"
        f"**Folder:** {d.get('folder_name')} (`{d.get('folder_id')}`)\n"
        f"**Scanned chat:** {d.get('scanned_chat')}\n"
        f"**Scanned:** {len(d['scanned'])} videos\n"
        f"**Selected:** {len(d['selected'])}\n"
        f"**Already uploaded (remembered):** {len(d.get('uploaded_msg_ids', []))}\n"
        f"**Busy:** {busy['running']}"
    )
    await m.reply(txt)


@app.on_message(control & filters.command("reset"))
async def cmd_reset(_, m: Message):
    state.data["scanned"] = []
    state.data["selected"] = []
    state.data["scanned_chat"] = None
    state.save()
    await m.reply("Scanned list & selection cleared.")


# ---------- folder ----------------------------------------------------------

@app.on_message(control & filters.command("folder"))
async def cmd_folder(_, m: Message):
    err = ensure_drive()
    if err:
        await m.reply(err); return
    if len(m.command) < 2:
        await m.reply("Usage: `/folder <name or drive-folder-id>`"); return
    arg = " ".join(m.command[1:]).strip()
    # Heuristic: a Drive id is a long token with no spaces / slashes.
    looks_like_id = " " not in arg and "/" not in arg and len(arg) >= 20
    try:
        if looks_like_id:
            meta = drive.get_folder_meta(arg)
            state.data["folder_id"] = meta["id"]
            state.data["folder_name"] = meta["name"]
        else:
            fid = drive.find_or_create_folder(arg)
            state.data["folder_id"] = fid
            state.data["folder_name"] = arg
        state.save()
        await m.reply(
            f"📁 Destination: **{state.data['folder_name']}**\n"
            f"`{state.data['folder_id']}`"
        )
    except Exception as e:
        await m.reply(f"Folder error: `{e}`")


# ---------- scanning --------------------------------------------------------

_VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv", ".3gp")
_FS_BAD = '<>:"/\\|?*\t\n\r'


def _is_video_msg(msg) -> bool:
    if getattr(msg, "video", None):
        return True
    doc = getattr(msg, "document", None)
    if doc:
        mt = (doc.mime_type or "").lower()
        fn = (doc.file_name or "").lower()
        if mt.startswith("video/"):
            return True
        if any(fn.endswith(ext) for ext in _VIDEO_EXTS):
            return True
    return False


def _sanitize(s: str, max_len: int = 120) -> str:
    s = "".join("_" if c in _FS_BAD else c for c in s).strip().strip(".")
    s = " ".join(s.split())  # collapse whitespace
    return s[:max_len].strip() or ""


def _media_info(msg):
    """Return (display_name, size, mime). Prefer caption → original filename → fallback."""
    media = msg.video or msg.document
    size = getattr(media, "file_size", 0) or 0
    mime = (getattr(media, "mime_type", None) or "video/mp4").lower()

    # 1) Caption (first non-empty line) — best human-readable name
    caption = (getattr(msg, "caption", None) or "").strip()
    base = ""
    if caption:
        base = _sanitize(caption.splitlines()[0])

    # 2) Original filename (only for documents)
    orig = getattr(media, "file_name", None)
    if not base and orig:
        base = _sanitize(orig.rsplit(".", 1)[0] if "." in orig else orig)

    # 3) Last-resort fallback
    if not base:
        base = f"video_{msg.id}"

    # Pick extension: from original filename → from mime → mp4
    ext = ""
    if orig and "." in orig:
        ext = "." + orig.rsplit(".", 1)[1].lower()
    elif mime.startswith("video/"):
        sub = mime.split("/", 1)[1]
        ext = {
            "mp4": ".mp4", "x-matroska": ".mkv", "quicktime": ".mov",
            "x-msvideo": ".avi", "webm": ".webm", "mp2t": ".ts",
        }.get(sub, ".mp4")
    else:
        ext = ".mp4"

    name = f"{base}_{msg.id}{ext}"  # append msg id to guarantee uniqueness
    return name, size, mime


def _chat_from_forward(m: Message):
    """Return (chat_id, label) if `m` is a forwarded message we can resolve, else None."""
    fc = getattr(m, "forward_from_chat", None)
    if fc:
        label = fc.title or fc.username or str(fc.id)
        return fc.id, label
    # private user forwards
    fu = getattr(m, "forward_from", None)
    if fu:
        label = fu.username or fu.first_name or str(fu.id)
        return fu.id, label
    return None


@app.on_message(control & filters.command("resolve"))
async def cmd_resolve(_, m: Message):
    """Reply to a forwarded message to learn its source chat id/title."""
    if not m.reply_to_message:
        await m.reply(
            "Reply to a **forwarded** message with `/resolve` and I'll tell you "
            "the source chat id."
        ); return
    info = _chat_from_forward(m.reply_to_message)
    if not info:
        await m.reply(
            "That message isn't a forward, or the source hides forward info. "
            "Forward a message **from the channel** to Saved Messages and try again."
        ); return
    cid, label = info
    await m.reply(f"📎 **{label}**\nchat id: `{cid}`\n\nUse it with `/scan {cid}`.")


@app.on_message(control & filters.command("scan"))
async def cmd_scan(_, m: Message):
    # Resolve the chat: either from a reply-to-forward, or from the first arg.
    chat_ref = None
    args = m.command[1:]

    if m.reply_to_message:
        info = _chat_from_forward(m.reply_to_message)
        if info:
            chat_ref = info[0]  # numeric id
            # All args are treated as the (optional) limit
        else:
            await m.reply(
                "Replied message isn't a forward I can resolve. Either forward a "
                "message **from the channel** to Saved Messages and reply to it "
                "with `/scan`, or use `/scan <chat> [limit]`."
            ); return

    if chat_ref is None:
        if not args:
            await m.reply(
                "Usage:\n"
                "• `/scan <chat> [limit]`  — `<chat>` = `@username`, invite link, or numeric id\n"
                "• Or **reply** to a forwarded message with `/scan [limit]`"
            ); return
        chat_ref = args[0]
        args = args[1:]

    # Optional limit. 0 / "all" / "*" = unlimited (whole chat history).
    limit = 0  # default: scan everything
    if args:
        tok = args[0].lower()
        if tok in ("all", "*", "0"):
            limit = 0
        else:
            try:
                limit = int(tok)
            except ValueError:
                await m.reply(
                    f"`{args[0]}` isn't a number. Usage: `/scan <chat> [limit]` "
                    "— limit is optional; default = scan all messages. "
                    "Use `0` or `all` for unlimited."
                ); return

    try:
        chat = await app.get_chat(chat_ref)
    except Exception as e:
        await m.reply(
            f"Cannot access chat `{chat_ref}`: {e}\n\n"
            "Tip: if you only know the channel name, **forward any message** from "
            "it to Saved Messages, then reply to it with `/scan`."
        ); return

    limit_label = "unlimited" if limit == 0 else str(limit)
    status = await m.reply(
        f"🔎 Scanning **{chat.title or chat.username or chat.id}** (limit {limit_label})…"
    )
    found = []
    checked = 0
    last_edit = time.time()
    # Pyrogram treats limit=0 as "no cap"
    async for msg in app.get_chat_history(chat.id, limit=limit):
        checked += 1
        if _is_video_msg(msg):
            name, size, _ = _media_info(msg)
            found.append({
                "chat": chat.id,
                "msg_id": msg.id,
                "name": name,
                "size": size,
                "date": msg.date.isoformat() if msg.date else None,
            })
        if time.time() - last_edit > 2:
            last_edit = time.time()
            try:
                await status.edit(
                    f"🔎 Scanning… checked **{checked}** messages, "
                    f"found **{len(found)}** videos"
                )
            except Exception:
                pass

    # Newest first from get_chat_history; flip so #1 = oldest for natural order
    found.reverse()
    state.data["scanned"] = found
    state.data["scanned_chat"] = chat.id
    state.data["selected"] = []
    state.save()
    total_size = sum(it["size"] for it in found)
    await status.edit(
        f"✅ Scan complete. Checked **{checked}** messages, "
        f"found **{len(found)}** videos (~{fmt_size(total_size)}).\n"
        f"Use `/list` then `/select_all` or `/select_range`."
    )


# ---------- listing & selection --------------------------------------------

@app.on_message(control & filters.command("list"))
async def cmd_list(_, m: Message):
    items = state.data["scanned"]
    if not items:
        await m.reply("No scanned items. Run `/scan <chat>` first."); return
    page = int(m.command[1]) if len(m.command) > 1 else 1
    per = 25
    pages = max(1, (len(items) + per - 1) // per)
    page = max(1, min(page, pages))
    start = (page - 1) * per
    sel = set(state.data["selected"])
    uploaded = set(state.data.get("uploaded_msg_ids", []))
    lines = [f"**Page {page}/{pages}** — {len(items)} videos, {len(sel)} selected"]
    for i, it in enumerate(items[start:start + per], start=start + 1):
        idx = i - 1
        if it["msg_id"] in uploaded:
            mark = "🟢"
        elif idx in sel:
            mark = "✅"
        else:
            mark = "▫️"
        name = it["name"][:55]
        lines.append(f"`#{i:>3}` {mark} `{fmt_size(it['size']):>9}`  {name}")
    if pages > 1:
        lines.append(f"\nNext: `/list {page + 1}`" if page < pages else "")
    await m.reply("\n".join(lines))


def _sel_summary() -> str:
    """One-line summary + mini bar showing selection vs total."""
    items = state.data["scanned"]
    sel = state.data["selected"]
    total_n = len(items)
    sel_n = len(sel)
    sel_size = sum(items[i]["size"] for i in sel if i < total_n)
    total_size = sum(it["size"] for it in items)
    pct = sel_n / total_n * 100 if total_n else 0
    bar = progress_bar(pct, width=15)
    hint = "Ready — run `/upload` to start." if sel_n else "Nothing selected yet."
    return (
        f"`{bar}` **{sel_n}/{total_n}** videos selected\n"
        f"Size: **{fmt_size(sel_size)}** of {fmt_size(total_size)} total\n"
        f"{hint}"
    )


@app.on_message(control & filters.command("select_all"))
async def cmd_select_all(_, m: Message):
    n = len(state.data["scanned"])
    if n == 0:
        await m.reply("Nothing scanned yet. Run `/scan` first."); return
    state.data["selected"] = list(range(n))
    state.save()
    await m.reply(f"✅ Selected all {n} items.\n\n{_sel_summary()}")


@app.on_message(control & filters.command("select_none"))
async def cmd_select_none(_, m: Message):
    state.data["selected"] = []
    state.save()
    await m.reply(f"Selection cleared.\n\n{_sel_summary()}")


@app.on_message(control & filters.command("select_range"))
async def cmd_select_range(_, m: Message):
    if len(m.command) < 3:
        await m.reply("Usage: `/select_range <from> <to>` (1-based, inclusive)"); return
    try:
        a, b = int(m.command[1]), int(m.command[2])
    except ValueError:
        await m.reply("from/to must be integers."); return
    n = len(state.data["scanned"])
    if n == 0:
        await m.reply("Nothing scanned."); return
    if a > b:
        a, b = b, a
    a = max(1, a); b = min(b, n)
    s = set(state.data["selected"])
    for i in range(a - 1, b):
        s.add(i)
    state.data["selected"] = sorted(s)
    state.save()
    await m.reply(f"Added **#{a}–#{b}**.\n\n{_sel_summary()}")


@app.on_message(control & filters.command("select"))
async def cmd_select_toggle(_, m: Message):
    if len(m.command) < 2:
        await m.reply("Usage: `/select <#> [<#>...]` — toggles each."); return
    n = len(state.data["scanned"])
    s = set(state.data["selected"])
    changed = 0
    for tok in m.command[1:]:
        try:
            i = int(tok.lstrip("#")) - 1
        except ValueError:
            continue
        if 0 <= i < n:
            if i in s: s.remove(i)
            else: s.add(i)
            changed += 1
    state.data["selected"] = sorted(s)
    state.save()
    await m.reply(f"Toggled {changed}.\n\n{_sel_summary()}")


@app.on_message(control & filters.command("skip_uploaded"))
async def cmd_skip_uploaded(_, m: Message):
    items = state.data["scanned"]
    uploaded = set(state.data.get("uploaded_msg_ids", []))
    s = [i for i in state.data["selected"] if items[i]["msg_id"] not in uploaded]
    removed = len(state.data["selected"]) - len(s)
    state.data["selected"] = s
    state.save()
    await m.reply(f"Removed {removed} already-uploaded items.\n\n{_sel_summary()}")


@app.on_message(control & filters.command("selected"))
async def cmd_selected(_, m: Message):
    sel = state.data["selected"]
    items = state.data["scanned"]
    if not sel:
        await m.reply("Nothing selected."); return
    total = sum(items[i]["size"] for i in sel)
    lines = [f"**Selected {len(sel)} videos** — total {fmt_size(total)}"]
    for i in sel[:30]:
        lines.append(f"`#{i + 1:>3}` `{fmt_size(items[i]['size']):>9}`  {items[i]['name'][:55]}")
    if len(sel) > 30:
        lines.append(f"…and {len(sel) - 30} more")
    await m.reply("\n".join(lines))


# ---------- upload pipeline -------------------------------------------------

@app.on_message(control & filters.command("cancel"))
async def cmd_cancel(_, m: Message):
    if not busy["running"]:
        await m.reply("Nothing running."); return
    cancel_flag["cancel"] = True
    await m.reply("🛑 Cancellation requested — will stop after current file.")


async def _upload_one(item: dict, status_msg: Message, idx: int, total: int,
                      batch_started: float, batch_done_bytes: list):
    """Stream one Telegram video straight into Google Drive — no disk."""
    chat = item["chat"]
    mid = item["msg_id"]
    name = item["name"]
    size = int(item["size"] or 0)
    if size <= 0:
        raise RuntimeError("Unknown file size — cannot stream")

    src = await app.get_messages(chat, mid)
    if src is None or src.empty:
        raise RuntimeError("Source message not available (deleted?)")

    # Pick mime type from filename
    mime = "video/mp4"
    if "." in name:
        ext = name.rsplit(".", 1)[1].lower()
        mime = {
            "mp4": "video/mp4", "m4v": "video/mp4",
            "mkv": "video/x-matroska", "mov": "video/quicktime",
            "avi": "video/x-msvideo", "webm": "video/webm",
            "ts": "video/mp2t",
        }.get(ext, "video/mp4")

    folder_id = state.data["folder_id"]
    loop = asyncio.get_event_loop()

    # Open Drive resumable session
    session_uri = await loop.run_in_executor(
        None,
        lambda: drive.start_resumable_session(name, folder_id, mime, size),
    )

    uploaded = 0
    t0 = time.time()
    last_edit = [0.0]

    async def render():
        now = time.time()
        if now - last_edit[0] < 3:
            return
        last_edit[0] = now
        pct = (uploaded / size * 100) if size else 0
        elapsed = max(0.001, now - t0)
        speed = uploaded / elapsed
        eta = (size - uploaded) / speed if speed > 0 else 0
        text = (
            f"**[{idx}/{total}]** 🔄 Streaming TG → Drive\n"
            f"`{name[:60]}`\n"
            f"`{progress_bar(pct)}` **{pct:5.1f}%**\n"
            f"{fmt_size(uploaded)} / {fmt_size(size)}  •  "
            f"{fmt_size(speed)}/s  •  ETA {fmt_eta(eta)}"
        )
        try:
            await status_msg.edit(text)
        except Exception:
            pass

    # Buffer Telegram's small chunks up to DEFAULT_CHUNK before PUTing to Drive.
    # Drive needs every non-final chunk to be a multiple of 256 KiB.
    buf = bytearray()
    response = None

    async for piece in app.stream_media(src):
        if cancel_flag["cancel"]:
            raise RuntimeError("Cancelled by user")
        buf.extend(piece)
        # Flush full chunks
        while len(buf) >= DEFAULT_CHUNK and uploaded + DEFAULT_CHUNK < size:
            chunk = bytes(buf[:DEFAULT_CHUNK])
            del buf[:DEFAULT_CHUNK]
            done, resp = await loop.run_in_executor(
                None,
                lambda c=chunk, off=uploaded: drive.upload_chunk(session_uri, c, off, size),
            )
            uploaded += len(chunk)
            await render()
            if done:
                response = resp
                break
        if response is not None:
            break

    # Send the remainder. Final PUT may be any size; intermediate must be 256KiB-aligned.
    if response is None:
        # If buffer is bigger than what's left of file, that's actually the final chunk.
        remaining = size - uploaded
        if len(buf) < remaining:
            # We somehow got fewer bytes than expected — Telegram stream ended early.
            raise RuntimeError(
                f"Stream ended early: got {uploaded + len(buf)} of {size} bytes"
            )
        final_chunk = bytes(buf[:remaining])
        done, resp = await loop.run_in_executor(
            None,
            lambda: drive.upload_chunk(session_uri, final_chunk, uploaded, size),
        )
        if not done:
            raise RuntimeError("Drive did not finalise after final chunk")
        uploaded += len(final_chunk)
        response = resp
        await render()

    batch_done_bytes.append(size)

    uploaded_ids = set(state.data.get("uploaded_msg_ids", []))
    uploaded_ids.add(mid)
    state.data["uploaded_msg_ids"] = sorted(uploaded_ids)
    state.save()

    return response or {}


async def _run_upload(m: Message, target_indices: list[int]):
    err = ensure_drive()
    if err:
        await m.reply(err); return
    if not state.data.get("folder_id"):
        await m.reply("Set destination folder first: `/folder <name>`"); return

    items = state.data["scanned"]
    targets = [items[i] for i in target_indices if 0 <= i < len(items)]
    if not targets:
        await m.reply("Nothing to upload."); return

    busy["running"] = True
    cancel_flag["cancel"] = False
    total_bytes = sum(t["size"] for t in targets)
    folder_name = state.data.get("folder_name") or state.data.get("folder_id") or "?"
    status = await m.reply(
        f"🚀 **Batch queued**\n"
        f"📂 Destination: **{folder_name}**\n"
        f"🎬 Videos: **{len(targets)}**\n"
        f"💾 Total size: **{fmt_size(total_bytes)}**\n"
        f"⏳ Starting…"
    )

    ok, fail, skipped = 0, 0, 0
    batch_done_bytes: list[int] = []
    batch_started = time.time()
    try:
        for idx, it in enumerate(targets, 1):
            if cancel_flag["cancel"]:
                done_bytes = sum(batch_done_bytes)
                elapsed = time.time() - batch_started
                await m.reply(
                    f"🛑 **Cancelled** after {fmt_eta(elapsed)}\n"
                    f"✅ {ok}  ❌ {fail}  remaining {len(targets) - idx + 1}\n"
                    f"Uploaded so far: {fmt_size(done_bytes)} / {fmt_size(total_bytes)}"
                )
                return
                return
            try:
                resp = await _upload_one(it, status, idx, len(targets), batch_started, batch_done_bytes)
                ok += 1
                done_bytes = sum(batch_done_bytes)
                batch_pct = done_bytes / total_bytes * 100 if total_bytes else 100
                link = resp.get("webViewLink") if isinstance(resp, dict) else None
                line = (
                    f"✅ **[{idx}/{len(targets)}]** `{it['name'][:55]}`\n"
                    f"`{progress_bar(batch_pct)}` **{batch_pct:.1f}%** overall "
                    f"({fmt_size(done_bytes)} / {fmt_size(total_bytes)})"
                )
                if link:
                    line += f" — [open in Drive]({link})"
                await m.reply(line, disable_web_page_preview=True)
            except Exception as e:
                fail += 1
                await m.reply(
                    f"❌ [{idx}/{len(targets)}] `{it['name'][:60]}`\n`{e}`"
                )
                traceback.print_exc()

        elapsed = time.time() - batch_started
        done_bytes = sum(batch_done_bytes)
        final_pct = done_bytes / total_bytes * 100 if total_bytes else 100
        await m.reply(
            f"🏁 **Batch complete** in {fmt_eta(elapsed)}\n"
            f"`{progress_bar(final_pct)}` **{final_pct:.1f}%**\n"
            f"✅ {ok} uploaded   ❌ {fail} failed\n"
            f"Total: {fmt_size(done_bytes)} / {fmt_size(total_bytes)}"
        )
    finally:
        busy["running"] = False
        cancel_flag["cancel"] = False


@app.on_message(control & filters.command("upload"))
async def cmd_upload(_, m: Message):
    if busy["running"]:
        await m.reply("Already running. Use `/cancel` first."); return
    sel = list(state.data["selected"])
    if not sel:
        await m.reply("Nothing selected. Use `/select_all` or `/select_range`."); return
    await _run_upload(m, sel)


@app.on_message(control & filters.command("upload_all"))
async def cmd_upload_all(_, m: Message):
    if busy["running"]:
        await m.reply("Already running. Use `/cancel` first."); return
    # Allow either `/upload_all <chat> [limit]` or reply-to-forward + `/upload_all [limit]`
    if len(m.command) < 2 and not m.reply_to_message:
        await m.reply(
            "Usage:\n"
            "• `/upload_all <chat> [limit]`\n"
            "• Or **reply** to a forwarded message with `/upload_all [limit]`"
        ); return
    await cmd_scan(_, m)
    if not state.data["scanned"]:
        return
    state.data["selected"] = list(range(len(state.data["scanned"])))
    state.save()
    await _run_upload(m, state.data["selected"])


# ---------- entrypoint ------------------------------------------------------

def main():
    if drive.is_authed():
        try:
            drive.load()
            print("Google Drive: authenticated.")
        except Exception as e:
            print(f"Google Drive load warning: {e}")
    else:
        print("Google Drive: NOT authenticated. Run `python auth_drive.py` once.")
    print(f"Control chat: {CONTROL_CHAT}  (send /help there once started)")
    print("Starting Telegram client…")
    app.run()


if __name__ == "__main__":
    main()
