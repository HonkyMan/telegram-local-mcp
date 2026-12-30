"""Selection, live authorization and bounded delivery for one specific message."""

from __future__ import annotations

import hmac
import io
import json
import re
from dataclasses import dataclass

from telethon import errors, functions, types, utils

from .cache import MIB, CacheError
from .preview import Preview, PreviewError, local_transcript, render

TEXT_CHUNK = 4000
_SUFFIXES = {
    "txt",
    "md",
    "csv",
    "tsv",
    "json",
    "xml",
    "log",
    "pdf",
    "doc",
    "docx",
    "xls",
    "xlsx",
    "ppt",
    "pptx",
    "rtf",
    "odt",
    "ods",
    "jpg",
    "jpeg",
    "gif",
    "png",
    "webp",
    "bmp",
    "tif",
    "tiff",
    "heic",
    "webm",
    "mp4",
    "m4a",
    "mov",
    "mkv",
    "mp3",
    "ogg",
    "oga",
    "opus",
    "wav",
    "flac",
    "zip",
    "7z",
    "rar",
}
_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
    "audio/ogg": "ogg",
    "video/mp4": "mp4",
    "application/zip": "zip",
    "text/plain": "txt",
}


class AttachmentError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass
class Delivery:
    data: dict
    image: bytes = b""


def protected(message, chat_id, entity=None):
    fwd = getattr(message, "fwd_from", None)
    return bool(
        str(chat_id) == "777000"
        or getattr(message, "sender_id", None) == 777000
        or any(
            getattr(peer, "user_id", None) == 777000
            for peer in (
                getattr(message, "from_id", None),
                getattr(fwd, "from_id", None),
                getattr(fwd, "saved_from_peer", None),
                getattr(fwd, "saved_from_id", None),
            )
        )
        or getattr(message, "noforwards", False)
        or getattr(getattr(message, "chat", None), "noforwards", False)
        or getattr(entity, "noforwards", False)
        or getattr(message, "ttl_period", None)
        or getattr(getattr(message, "media", None), "ttl_seconds", None)
        or getattr(message, "restriction_reason", None)
    )


def _photo_size(photo):
    # Select a still explicitly: some photos also have video_sizes.
    sizes = []
    for s in photo.sizes:
        if isinstance(s, types.PhotoCachedSize):
            sizes.append((len(s.bytes), s.type))
        elif isinstance(s, types.PhotoSizeProgressive) and s.sizes:
            sizes.append((max(s.sizes), s.type))
        elif isinstance(s, types.PhotoSize):
            sizes.append((s.size, s.type))
    return max(sizes, default=(0, None))


def describe(message, chat_id, session, entity=None):
    media = getattr(message, "media", None)
    if not media:
        return None
    if protected(message, chat_id, entity):
        return {"kind": "restricted", "available": False}
    if isinstance(media, types.MessageMediaWebPage):
        return {"kind": "link_preview", "available": False}
    duration = None
    name = ""
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        source = media.photo
        size, _ = _photo_size(source)
        kind, mime = "photo", "image/jpeg"
    elif isinstance(media, types.MessageMediaDocument) and isinstance(
        media.document, types.Document
    ):
        source = media.document
        size = source.size
        mime = source.mime_type.lower().split(";")[0].strip()
        if not re.fullmatch(r"[a-z0-9.+-]{1,24}/[a-z0-9.+_-]{1,90}", mime):
            mime = "application/octet-stream"
        kind = {"image": "image", "video": "video", "audio": "audio"}.get(
            mime.split("/")[0], "document"
        )
        for a in source.attributes:
            if isinstance(a, types.DocumentAttributeFilename):
                name = re.split(r"[/\\]", a.file_name)[-1]
                name = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", name)
            elif isinstance(a, types.DocumentAttributeAudio):
                kind = "voice" if a.voice else "audio"
                duration = a.duration
            elif isinstance(a, types.DocumentAttributeVideo):
                kind = "video_note" if a.round_message else "video"
                duration = a.duration
            elif isinstance(a, types.DocumentAttributeSticker):
                kind = "sticker"
    else:
        return {"kind": "unsupported", "available": False}

    data = {
        "kind": kind,
        "name": name or None,
        "mime_type": mime,
        "size_bytes": size,
        "available": bool(size and size > 0 and session),
    }
    if duration is not None and 0 <= duration <= 864000:
        data["duration_seconds"] = duration
    if getattr(message, "grouped_id", None):
        data["album_id"] = str(message.grouped_id)
    if data["available"]:
        identity = json.dumps(
            [str(chat_id), message.id, source.id, kind, size, mime, name], separators=(",", ":")
        ).encode()
        # The token changes on account or attachment replacement. Telegram file
        # references expire independently and must never be returned to agents.
        data["attachment_id"] = hmac.digest(
            session.encode(), b"attachment-v1\0" + identity, "sha256"
        ).hex()
    return data


class _BoundedBuffer(io.BytesIO):
    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def write(self, data):
        if self.tell() + len(data) > self.limit:
            raise AttachmentError("attachment_size_mismatch")
        return super().write(data)


async def _download(client, message, size):
    with _BoundedBuffer(size) as out:
        kwargs = {}
        if isinstance(message.media, types.MessageMediaPhoto):
            _, kwargs["thumb"] = _photo_size(message.media.photo)
        await client.download_media(message, file=out, **kwargs)
        raw = out.getvalue()
    if len(raw) != size:
        raise AttachmentError("attachment_size_mismatch")
    return raw


async def _transcript(client, dialog, message):
    try:
        result = await client(
            functions.messages.TranscribeAudioRequest(peer=dialog.input_entity, msg_id=message.id)
        )
    except errors.FloodWaitError:
        raise
    except errors.RPCError:
        raise AttachmentError("telegram_transcription_unavailable") from None
    if result.pending:
        raise AttachmentError("transcription_pending")
    if not result.text:
        raise AttachmentError("transcription_unavailable")
    return Preview(text=result.text, kind="transcript")


def _suffix(info):
    ext = (info["name"] or "").lower().rpartition(".")[2]
    return _TYPES.get(info["mime_type"], ext if ext in _SUFFIXES else "bin")


async def _source(adapter, client, item, chat_id, message_id, attachment_id):
    from .adapter import TelegramError

    try:
        dialog = await adapter._peer(client, chat_id)
        message = await client.get_messages(dialog.input_entity, ids=message_id)
    except (
        errors.ChannelPrivateError,
        errors.UserNotParticipantError,
        errors.ChannelInvalidError,
        errors.ChatForbiddenError,
        errors.MessageIdInvalidError,
        errors.PeerIdInvalidError,
        errors.ChatAdminRequiredError,
        TelegramError,
    ):
        item.invalidate()
        raise AttachmentError("attachment_access_lost") from None
    if (
        not isinstance(message, types.Message)
        or message.id != message_id
        or str(utils.get_peer_id(message.peer_id)) != chat_id
    ):
        item.invalidate()
        raise AttachmentError("attachment_access_lost")
    info = describe(message, chat_id, adapter._credentials.session, dialog.entity)
    if not info or not info["available"]:
        item.invalidate()
        raise AttachmentError("attachment_unavailable")
    if not hmac.compare_digest(info["attachment_id"], attachment_id):
        item.invalidate(keep=info["attachment_id"])
        raise AttachmentError("attachment_changed_refresh_history")
    return dialog, message, info


async def deliver(
    adapter,
    manager,
    key,
    *,
    chat_id,
    message_id,
    attachment_id,
    mode,
    page,
    offset,
    member,
    second,
    owner,
):
    from .adapter import TelegramError, safe_content

    with manager.item(chat_id, message_id) as item:
        try:
            async with adapter.connection() as client:
                dialog, message, info = await _source(
                    adapter, client, item, chat_id, message_id, attachment_id
                )
                policy = manager.policy()
                size = info["size_bytes"]
                if size > policy.max_file_mb * MIB:
                    raise CacheError("attachment_too_large")
                item.bind(attachment_id, key() if policy.enabled else None)
                name = info["name"] or ""
                result = {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "attachment_id": attachment_id,
                    "mode": mode,
                    "size_bytes": size,
                    "mime_type": info["mime_type"],
                    "name": safe_content(name, adapter._secrets, 240) or None,
                }
                variant = f"v1:{mode}:{page}:{member}:{second}"
                cached = item.read(variant) if mode != "original" else None
                if cached is not None:
                    view = Preview.unpack(cached)
                    result["cache"] = "preview_hit"
                elif mode == "transcript":
                    if info["kind"] not in ("voice", "video_note"):
                        raise AttachmentError("telegram_transcription_requires_voice_or_video_note")
                    view = await _transcript(client, dialog, message)
                    result["cache"] = "miss" if policy.enabled else "disabled"
                else:
                    if mode == "frame" and info["kind"] not in ("video", "video_note"):
                        raise AttachmentError("video_required")
                    if mode == "local_transcript" and info["kind"] not in (
                        "voice",
                        "audio",
                        "video",
                        "video_note",
                    ):
                        raise AttachmentError("audio_or_video_required")
                    if mode == "preview" and info["kind"] in (
                        "voice",
                        "audio",
                        "video",
                        "video_note",
                    ):
                        raise AttachmentError("select_frame_transcript_or_original")
                    raw = item.read("original")
                    result["cache"] = (
                        "hit" if raw is not None else "miss" if policy.enabled else "disabled"
                    )
                    item.reserve(size, export=mode == "original", cached=raw is not None)
                    if raw is None:
                        raw = await _download(client, message, size)
                        item.write("original", raw)
                    if mode == "original":
                        result.update(
                            item.write(
                                "copy", raw, area="temporary", owner=owner, suffix=_suffix(info)
                            )
                        )
                        return Delivery(result)
                    view = (
                        local_transcript(raw, second)
                        if mode == "local_transcript"
                        else render(
                            raw,
                            name,
                            info["mime_type"],
                            page=page,
                            member=member,
                            frame_second=second if mode == "frame" else None,
                        )
                    )
                if cached is None:
                    item.write(variant, view.pack(), area="previews" if view.image else "extracted")
                text = safe_content(view.text, adapter._secrets, len(view.text))
                if offset > len(text):
                    raise PreviewError("invalid_offset")
                end = offset + TEXT_CHUNK
                result.update(
                    format=view.kind,
                    page=page,
                    pages=view.pages,
                    offset=offset,
                    next_offset=end if end < len(text) else None,
                    text=text[offset:end],
                    truncated=view.truncated,
                    member=member or None,
                )
                if mode in ("frame", "local_transcript"):
                    result["second"] = second
                if mode == "local_transcript" and view.truncated:
                    result["next_second"] = second + 60
                return Delivery(result, view.image if not offset else b"")
        except TelegramError as exc:
            if exc.code == "session_revoked":
                item.invalidate()
            raise
