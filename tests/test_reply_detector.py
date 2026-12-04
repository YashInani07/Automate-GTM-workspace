from app.services.reply_detector import normalize_subject, parse_email

RAW = (
    b"From: Jane Doe <Jane@Acme.com>\r\n"
    b"Subject: Re: Fwd: Scaling payouts at Acme\r\n"
    b"Message-ID: <reply-1@acme.com>\r\n"
    b"In-Reply-To: <sent-1@gmail.com>\r\n"
    b"References: <sent-0@gmail.com> <sent-1@gmail.com>\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
    b"Sounds interesting, let's talk Tuesday."
)


def test_normalize_subject_strips_nested_prefixes():
    assert normalize_subject("RE: Fwd: re: Hello") == "hello"


def test_parse_email_extracts_threading_headers():
    mail = parse_email(RAW)
    assert mail.from_email == "jane@acme.com"
    assert mail.in_reply_to == "<sent-1@gmail.com>"
    assert mail.references == ["<sent-0@gmail.com>", "<sent-1@gmail.com>"]
    assert mail.snippet.startswith("Sounds interesting")
    assert normalize_subject(mail.subject) == "scaling payouts at acme"
