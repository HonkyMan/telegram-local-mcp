"""Bounded attachment previews. No network, external document relationships or extraction paths."""

from __future__ import annotations

import codecs
import io
import json
import math
import os
import re
import subprocess
import sys
import wave
import zipfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .cache import MIB

MAX_TEXT = 256_000
_MAX_MEMBER = 8 * MIB
_MAX_FILES = 2000
_MAX_EDGE = 1600
_MAX_IMAGE = 4 * MIB


class PreviewError(Exception):
    def __init__(self, code="attachment_preview_unavailable"):
        self.code = code
        super().__init__(code)


@dataclass
class Preview:
    text: str = ""
    image: bytes = b""
    pages: int = 1
    truncated: bool = False
    kind: str = "text"

    def __post_init__(self):
        if len(self.text) > MAX_TEXT:
            self.text = self.text[:MAX_TEXT]
            self.truncated = True
        if len(self.image) > _MAX_IMAGE:
            raise PreviewError("attachment_preview_too_large")

    def pack(self):
        header = json.dumps(
            {
                "text": self.text,
                "pages": self.pages,
                "truncated": self.truncated,
                "kind": self.kind,
            },
            ensure_ascii=False,
        ).encode()
        return header + b"\n" + self.image

    @classmethod
    def unpack(cls, payload):
        header, image = payload.split(b"\n", 1)
        return cls(**json.loads(header), image=image)


def _jpeg(image):
    from PIL import Image, ImageOps

    if image.width * image.height > 32_000_000 or max(image.size) > 32768:
        raise PreviewError("attachment_pixels_exceeded")
    image.thumbnail((_MAX_EDGE, _MAX_EDGE))
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info:
        flat = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        image = flat
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=86)
    return buf.getvalue()


def _image(raw):
    from PIL import Image

    try:
        with Image.open(
            io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF")
        ) as image:
            return Preview(image=_jpeg(image), kind="image")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PreviewError() from None


def _pdf(raw, page):
    import pypdfium2 as pdf

    try:
        with pdf.PdfDocument(raw) as document:
            if page > len(document):
                raise PreviewError("invalid_page")
            with closing(document[page - 1]) as sheet:
                width, height = sheet.get_size()
                if not all(math.isfinite(n) and 0 < n <= 100000 for n in (width, height)):
                    raise PreviewError()
                scale = min(3, _MAX_EDGE / max(width, height))
                with closing(sheet.get_textpage()) as text:
                    count = text.count_chars()
                    value = text.get_text_range(count=min(count, MAX_TEXT)) if count else ""
                with closing(sheet.render(scale=scale, may_draw_forms=False)) as bitmap:
                    image = _jpeg(bitmap.to_pil())
                return Preview(value, image, len(document), count > MAX_TEXT, "pdf")
    except (pdf.PdfiumError, ValueError, OverflowError):
        raise PreviewError("pdf_unreadable_or_encrypted") from None


def _read(archive, item):
    info = archive.getinfo(item) if isinstance(item, str) else item
    if (
        info.flag_bits & 1
        or info.file_size > _MAX_MEMBER
        or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
    ):
        raise PreviewError("archive_member_unavailable")
    with archive.open(info) as member:
        data = member.read(_MAX_MEMBER + 1)
    if len(data) != info.file_size or len(data) > _MAX_MEMBER:
        raise PreviewError("archive_member_unavailable")
    return data


def _xml(archive, name):
    from defusedxml.ElementTree import fromstring

    return fromstring(_read(archive, name), forbid_dtd=True)


def _word(archive):
    doc = _xml(archive, "word/document.xml")
    lines = ["".join(n.text or "" for n in p.findall(".//{*}t")) for p in doc.findall(".//{*}p")]
    return Preview("\n".join(lines), kind="docx")


def _excel(archive, page):
    sheets = sorted(
        (n for n in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet[0-9]{1,6}\.xml", n)),
        key=lambda n: int(n[19:-4]),
    )
    if not sheets or page > len(sheets):
        raise PreviewError("invalid_page")
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = _xml(archive, "xl/sharedStrings.xml")
        shared = ["".join(t.text or "" for t in s.findall(".//{*}t")) for s in strings]
    name = sheets[page - 1]
    result = io.StringIO()
    result.write(name + "\n")
    for row in _xml(archive, name).findall(".//{*}row"):
        for cell in row.findall("{*}c"):
            kind = cell.get("t")
            value = cell.findtext("{*}v", "")
            if kind == "s":
                if not value.isdecimal() or int(value) >= len(shared):
                    raise PreviewError()
                value = shared[int(value)]
            elif kind == "inlineStr":
                value = "".join(n.text or "" for n in cell.findall(".//{*}t"))
            formula = cell.findtext("{*}f")
            result.write(
                cell.get("r", "?") + " " + ("=" + formula + " → " if formula else "") + value + "\t"
            )
            if result.tell() > MAX_TEXT:
                return Preview(result.getvalue(), pages=len(sheets), kind="xlsx", truncated=True)
        result.write("\n")
    return Preview(result.getvalue(), pages=len(sheets), kind="xlsx")


def _zip(raw, page, member):
    import struct
    from xml.etree.ElementTree import ParseError

    from defusedxml.common import DefusedXmlException

    # Bound central directory allocation before ZipFile constructs objects.
    end = raw.rfind(b"PK\x05\x06", max(0, len(raw) - 65557))
    if end < 0 or end + 22 > len(raw):
        raise PreviewError("invalid_archive")
    count, size = struct.unpack_from("<HI", raw, end + 10)
    if count > _MAX_FILES or size > 2 * MIB:
        raise PreviewError("archive_too_large")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > _MAX_FILES:
                raise PreviewError("archive_too_large")
            if member:
                if member > len(entries) or entries[member - 1].is_dir():
                    raise PreviewError("invalid_archive_member")
                item = entries[member - 1]
                data = _read(archive, item)
                return render(data, item.filename, "", page=page, nested=True)
            if "word/document.xml" in archive.namelist():
                if page != 1:
                    raise PreviewError("invalid_page")
                return _word(archive)
            if "xl/workbook.xml" in archive.namelist():
                return _excel(archive, page)
            if page != 1:
                raise PreviewError("invalid_page")
            lines = [
                f"{i}\t{entry.file_size}\t{json.dumps(entry.filename[:240], ensure_ascii=False)}"
                for i, entry in enumerate(entries, 1)
            ]
            return Preview("\n".join(lines), kind="zip")
    except (
        zipfile.BadZipFile,
        KeyError,
        ValueError,
        ParseError,
        DefusedXmlException,
        NotImplementedError,
    ):
        raise PreviewError("invalid_archive") from None


def _ffmpeg():
    candidates = [os.getenv("TG_LOCAL_FFMPEG")]
    if sys.platform != "win32":
        candidates += ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"]
    exe = next(
        (str(p) for p in candidates if p and Path(p).is_absolute() and Path(p).is_file()), None
    )
    if not exe:
        raise PreviewError("local_ffmpeg_unavailable")
    # No shell, URL or media-controlled path. Input and output use pipes.
    return [
        exe,
        "-nostdin",
        "-loglevel",
        "error",
        "-max_alloc",
        "67108864",
        "-protocol_whitelist",
        "pipe",
        "-format_whitelist",
        "mov,matroska,webm,avi,mpeg,mpegts,ogg,mp3,flac,wav,aac",
        "-threads",
        "1",
        "-i",
        "pipe:0",
    ]


def _process(cmd, raw, timeout, failure):
    try:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SystemRoot", "WINDIR")}
        result = subprocess.run(
            cmd,
            check=False,
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise PreviewError(failure) from None
    if result.returncode or not result.stdout:
        raise PreviewError(failure)
    return result.stdout


def _frame(raw, second):
    cmd = [
        *_ffmpeg(),
        "-ss",
        str(second),
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        "scale=1280:1280:force_original_aspect_ratio=decrease",
        "-threads",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    jpeg = _process(cmd, raw, 12, "video_frame_unavailable")
    if not jpeg.startswith(b"\xff\xd8"):
        raise PreviewError("video_frame_unavailable")
    return Preview(image=jpeg, kind="frame")


def local_transcript(raw, second):
    """Optional offline whisper.cpp with local paths configured outside MCP."""
    cli, model = (os.environ.get(k) for k in ("TG_LOCAL_WHISPER_CLI", "TG_LOCAL_WHISPER_MODEL"))
    if not all(p and Path(p).is_absolute() and Path(p).is_file() for p in (cli, model)):
        raise PreviewError("local_transcriber_unavailable")
    cmd = [
        *_ffmpeg(),
        "-ss",
        str(second),
        "-t",
        "61",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "pipe:1",
    ]
    pcm = _process(cmd, raw, 12, "audio_decode_failed")
    limit = 60 * 16000 * 2
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(pcm[:limit])
    text = _process(
        [cli, "-m", model, "-l", "auto", "-nt", "-np", "-f", "-"],
        buf.getvalue(),
        45,
        "local_transcription_failed",
    )
    return Preview(
        text.decode("utf-8", "replace").strip(), kind="local_transcript", truncated=len(pcm) > limit
    )


def render(raw, name, mime_type, *, page=1, member=0, frame_second=None, nested=False):
    if frame_second is not None:
        return _frame(raw, frame_second)
    if raw.startswith(b"PK\x03\x04") and not nested:
        return _zip(raw, page, member)
    if member:
        raise PreviewError("invalid_archive_member")
    if raw.startswith(b"%PDF-"):
        return _pdf(raw, page)
    if page != 1:
        raise PreviewError("invalid_page")
    if (
        mime_type.startswith("image/")
        or raw.startswith((b"\xff\xd8", b"\x89PNG", b"GIF8", b"BM", b"II*\x00", b"MM\x00*"))
        or raw[:4] == b"RIFF"
        and raw[8:12] == b"WEBP"
    ):
        return _image(raw)
    if (
        mime_type.startswith("text/")
        or mime_type in ("application/json", "application/xml")
        or name.lower().endswith(
            (".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log", ".srt", ".yaml", ".yml")
        )
    ):
        charset = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
        try:
            text = codecs.getincrementaldecoder(charset)().decode(
                raw[: MAX_TEXT * 4], final=len(raw) <= MAX_TEXT * 4
            )
        except UnicodeError:
            raise PreviewError("attachment_text_encoding_unsupported") from None
        return Preview(text, truncated=len(raw) > MAX_TEXT * 4)
    raise PreviewError("use_original_for_this_format")


def check_runtime():
    """Verify native dependencies in the actual executable without an account or network."""
    import tempfile

    from cryptography.fernet import Fernet
    from PIL import Image

    from .cache import CacheManager
    from .paths import ensure_private_dir

    doc = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(doc, "PDF")
    pdf = render(doc.getvalue(), "scan.pdf", "application/pdf")
    if not pdf.image.startswith(b"\xff\xd8") or pdf.pages != 1:
        raise PreviewError()
    workbook = io.BytesIO()
    with zipfile.ZipFile(workbook, "w") as archive:
        archive.writestr("word/document.xml", "<doc><p><t>document</t></p></doc>")
    if render(workbook.getvalue(), "test.docx", "").text != "document":
        raise PreviewError()
    with tempfile.TemporaryDirectory() as temporary:
        state = ensure_private_dir(Path(temporary).resolve() / "state")
        store = CacheManager(state, state)
        key = Fernet.generate_key()
        with store.item("1", 1) as item:
            item.bind("diagnostic", key)
            item.reserve(len(pdf.image))
            item.write("original", pdf.image)
        with store.item("1", 1) as item:
            item.bind("diagnostic", key)
            if item.read("original") != pdf.image:
                raise PreviewError()
        if store.clear()["deleted"] != 1:
            raise PreviewError()
    return {"ok": True, "pdf": True, "jpeg": True, "docx": True, "encrypted_cache": True}
