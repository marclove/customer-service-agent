from pathlib import Path

from csagent.ingress.parser import parse_email

FIXTURE = Path("fixtures/emails/wismo_shipped.eml")


def test_parse_email_extracts_fields():
    parsed = parse_email(FIXTURE.read_bytes())
    assert parsed.from_addr == "dana@example.com"
    assert parsed.subject == "Where is my order O-1001?"
    assert "hasn't arrived" in parsed.body
    assert parsed.message_id == "<msg-wismo-1@example.com>"


def test_parse_email_prefers_plain_text_part():
    raw = (
        b"From: a@example.com\r\nTo: support@aureliahome.example\r\n"
        b"Subject: hi\r\nMessage-ID: <m1@example.com>\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/alternative; boundary="B"\r\n\r\n'
        b"--B\r\nContent-Type: text/plain\r\n\r\nplain body\r\n"
        b"--B\r\nContent-Type: text/html\r\n\r\n<p>html body</p>\r\n--B--\r\n"
    )
    assert parse_email(raw).body.strip() == "plain body"
