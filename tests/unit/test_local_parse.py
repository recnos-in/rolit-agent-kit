import pytest

from rolit.client.errors import InvalidRequestError
from rolit.modal import Document


def make_pdf(pages: list[str]) -> bytes:
    """Minimal text PDF, built by hand so tests need no PDF-writing dependency."""
    objs: list[bytes] = []
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    font_id = 3 + 2 * n
    for i, text in enumerate(pages):
        content_id = 4 + 2 * i
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)
    return out


def test_pdf_pages_carry_page_and_char_span():
    doc = Document.from_bytes(
        make_pdf(["Total 42 USD", "Serial ABC123"]), "application/pdf", "r.pdf"
    )
    parsed = doc.parse_locally()
    hits = parsed.find("ABC123")
    assert len(hits) == 1
    loc = hits[0].locator
    assert loc.kind == "page_span" and loc.page == 2
    start, end = loc.char_span
    assert parsed.pages[1].text[start:end] == "ABC123"
    assert hits[0].source_id == "r.pdf" and hits[0].digest.startswith("sha256:")


def test_text_document_is_page_one():
    parsed = Document.from_bytes(b"hello world", "text/plain").parse_locally()
    assert parsed.find("world")[0].locator.char_span == (6, 11)


def test_unsupported_mime_points_to_extractions():
    with pytest.raises(InvalidRequestError, match="extractions"):
        Document.from_bytes(b"x", "image/png").parse_locally()


def test_span_outside_page_rejected():
    parsed = Document.from_bytes(b"abc", "text/plain").parse_locally()
    with pytest.raises(ValueError):
        parsed.pages[0].span(0, 99)
