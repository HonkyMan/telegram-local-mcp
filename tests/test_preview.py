import io
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from telegram_local_mcp.preview import MAX_TEXT, Preview, PreviewError, render


def pdf_file():
    data = bytearray(b"%PDF-1.4\n")
    line = b"BT /F1 14 Tf 12 70 Td (SYNTHETIC_9215) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 250 100] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(line), line),
    ]
    table = []
    for i, entry in enumerate(objects, 1):
        table.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (i, entry)
    first = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % n for n in table)
    data += b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % first
    return bytes(data)


def archive(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, value in files.items():
            z.writestr(name, value)
    return stream.getvalue()


def test_pdf_page_and_picture():
    result = render(pdf_file(), "report.pdf", "application/pdf")
    assert result.text == "SYNTHETIC_9215" and result.pages == 1
    assert result.image.startswith(b"\xff\xd8")
    assert result == Preview.unpack(result.pack())
    with pytest.raises(PreviewError, match="invalid_page"):
        render(pdf_file(), "", "", page=2)
    with pytest.raises(PreviewError):
        render(b"%PDF-invalid", "", "")


def test_image_no_exif():
    png = Path(__file__).parents[1] / "assets" / "telegram-local.png"
    preview = render(png.read_bytes(), "photo.jpg", "image/jpeg")
    with Image.open(io.BytesIO(preview.image)) as pic:
        assert pic.size == (256, 256) and pic.format == "JPEG" and not pic.getexif()
    with pytest.raises(PreviewError):
        render(b"unrecognized", "", "image/jpeg")


def test_docx_and_workbook():
    word = archive(
        {
            "word/document.xml": '<w:document xmlns:w="urn:x"><w:p><w:r><w:t>Привет</w:t></w:r></w:p></w:document>'
        }
    )
    assert render(word, "first.docx", "").text == "Привет"
    excel = archive(
        {
            "xl/workbook.xml": "<workbook/>",
            "xl/worksheets/sheet2.xml": '<sheet><row><c r="B5"><v>15</v></c></row></sheet>',
            "xl/sharedStrings.xml": "<sst><si><t>Итого</t></si></sst>",
            "xl/worksheets/sheet1.xml": '<sheet xmlns="urn:x"><row><c r="A1" t="s"><v>0</v></c><c r="A2"><f>SUM(1,2)</f><v>3</v></c></row></sheet>',
        }
    )
    result = render(excel, "file.xlsx", "")
    assert result.pages == 2 and "A1 Итого" in result.text and "A2 =SUM(1,2) → 3" in result.text
    assert "B5 15" in render(excel, "file.xlsx", "", page=2).text


def test_zip_no_extraction_or_xml_entities(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = archive(
        {"../../item.txt": "abc", "pic.pdf": pdf_file(), "big.txt": bytes(9 * 1024 * 1024)}
    )
    assert "pic.pdf" in render(data, "a.zip", "").text
    assert render(data, "a.zip", "", member=1).text == "abc"
    assert render(data, "a.zip", "", member=2).kind == "pdf"
    with pytest.raises(PreviewError, match="archive_member_unavailable"):
        render(data, "a.zip", "", member=3)
    with pytest.raises(PreviewError, match="invalid_archive_member"):
        render(data, "a.zip", "", member=4)
    bad = archive({"word/document.xml": '<!DOCTYPE foo [<!ENTITY x "no">]><p>&x;</p>'})
    with pytest.raises(PreviewError, match="invalid_archive"):
        render(bad, "", "")
    assert list(tmp_path.iterdir()) == []


def test_plain_text_bounded_and_unknown_format():
    value = render(("ё" * (MAX_TEXT + 1)).encode(), "test.txt", "")
    assert value.truncated and len(value.text) == MAX_TEXT
    assert render("hello".encode("utf-16"), "test.csv", "").text == "hello"
    with pytest.raises(PreviewError, match="use_original"):
        render(b"video", "file.mov", "video/quicktime")


def test_video_frame_invocation_has_no_input_path_or_network(monkeypatch):
    from types import SimpleNamespace

    from telegram_local_mcp import preview

    monkeypatch.setenv("TG_LOCAL_FFMPEG", sys.executable)

    def run(cmd, **kwargs):
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"
        assert cmd[cmd.index("-i") + 1] == "pipe:0"
        assert cmd[cmd.index("-ss") + 1] == "7"
        assert kwargs["input"] == b"mock video"
        return SimpleNamespace(returncode=0, stdout=b"\xff\xd8\xff")

    monkeypatch.setattr(preview.subprocess, "run", run)
    assert render(b"mock video", "file.mp4", "video/mp4", frame_second=7).kind == "frame"


def test_offline_voice_clip_is_bounded_and_piped(monkeypatch, tmp_path):
    import wave

    from telegram_local_mcp import preview

    monkeypatch.delenv("TG_LOCAL_WHISPER_CLI", raising=False)
    with pytest.raises(PreviewError, match="local_transcriber_unavailable"):
        preview.local_transcript(b"x", 0)
    model = tmp_path / "test-model.bin"
    model.write_bytes(b"fixture")
    monkeypatch.setenv("TG_LOCAL_WHISPER_CLI", sys.executable)
    monkeypatch.setenv("TG_LOCAL_WHISPER_MODEL", str(model))
    monkeypatch.setenv("TG_LOCAL_FFMPEG", sys.executable)

    def process(cmd, raw, timeout, failure):
        if "-protocol_whitelist" in cmd:
            assert cmd[cmd.index("-ss") + 1] == "60"
            assert cmd[cmd.index("-t") + 1] == "61"
            return bytes(61 * 32000)
        assert cmd[-1] == "-" and str(model) in cmd
        with wave.open(io.BytesIO(raw)) as audio:
            assert audio.getnframes() == 60 * 16000 and audio.getnchannels() == 1
        return "Проверка".encode()

    monkeypatch.setattr(preview, "_process", process)
    result = preview.local_transcript(b"synthetic", 60)
    assert result.text == "Проверка" and result.truncated


def test_large_multibyte_text_clips_without_cutting_utf8():
    data = ("💡" * 300000 + "!").encode()
    result = render(b"!" + data, "a.txt", "")
    assert result.truncated and len(result.text) == MAX_TEXT
