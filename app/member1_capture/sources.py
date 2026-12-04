"""MEMBER 1 - Message sources.

OOP: MessageSource is the base class. Each subclass knows how to read ONE
kind of input and overrides load(). The pipeline only ever calls
source.parse() and never cares which kind it got (polymorphism).
"""
import hashlib
import io
import re
from email import message_from_bytes, policy
from email.utils import parsedate_to_datetime


class MessageSource:
    channel = "note"
    needs_tag = False          # True: only goes to the AI if the subject has TASK_TAG (whole-inbox feeds)
    mailbox_owner = None       # user_id whose mailbox this came from, if known

    def __init__(self):
        self.sender = ""
        self.recipients = ""
        self.sent_at = None        # "YYYY-MM-DD HH:MM:SS"
        self.subject = ""
        self.body = ""
        self.message_id = None

    def load(self, raw):
        """Fill in the fields from raw input. Each subclass writes its own."""
        raise NotImplementedError

    def parse(self):
        """The text the redactor and the AI will read."""
        return f"Subject: {self.subject}\n\n{self.body}".strip()

    def thread_key(self):
        """Emails in the same conversation share a subject once Re:/Fw: is removed."""
        subject = re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", self.subject or "", flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", subject).strip().lower() or None

    def ensure_message_id(self):
        """If the input has no ID, make one from its content so duplicates are still caught."""
        if not self.message_id:
            digest = hashlib.sha256(f"{self.sender}|{self.sent_at}|{self.subject}|{self.body}".encode()).hexdigest()
            self.message_id = f"<hash-{digest[:24]}>"
        return self.message_id


class OutlookSource(MessageSource):
    """An .eml file saved from Outlook."""
    channel = "outlook"

    def load(self, raw):
        msg = message_from_bytes(raw, policy=policy.default)
        self.sender = str(msg.get("From", ""))
        self.recipients = str(msg.get("To", ""))
        self.subject = str(msg.get("Subject", ""))
        self.message_id = str(msg.get("Message-ID", "")).strip() or None
        try:
            self.sent_at = parsedate_to_datetime(str(msg.get("Date"))).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            self.sent_at = None
        part = msg.get_body(preferencelist=("plain",))
        self.body = part.get_content().strip() if part else ""
        return self


class HeaderTextSource(MessageSource):
    """Plain text that may start with From:/To:/Sent:/Subject: lines (shared by Teams, PDF, notes)."""

    def load_text(self, text):
        headers, body_lines, in_headers = {}, [], True
        for line in text.replace("\r", "").split("\n"):
            m = re.match(r"^(From|To|Sent|Date|Subject)\s*:\s*(.*)$", line, flags=re.IGNORECASE) if in_headers else None
            if m:
                headers[m.group(1).lower()] = m.group(2).strip()
            else:
                if line.strip():
                    in_headers = False
                body_lines.append(line)
        self.sender = headers.get("from", "")
        self.recipients = headers.get("to", "")
        self.subject = headers.get("subject", "")
        self.sent_at = self._clean_date(headers.get("sent") or headers.get("date"))
        self.body = "\n".join(body_lines).strip()
        if not self.subject:                               # no Subject line: use the first line of text
            self.subject = self.body.split("\n", 1)[0][:80]
        return self

    @staticmethod
    def _clean_date(text):
        from datetime import datetime
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d %B %Y %H:%M", "%d/%m/%Y %H:%M"):
            try:
                return datetime.strptime((text or "").strip(), fmt).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
        return None


class TeamsSource(HeaderTextSource):
    """A Teams message pasted into the app (or sent by a Teams add-in later)."""
    channel = "teams"

    def load(self, raw):
        return self.load_text(raw if isinstance(raw, str) else raw.decode("utf8", "replace"))


class NoteSource(HeaderTextSource):
    """Meeting notes pasted into the app or a .txt file."""
    channel = "note"

    def load(self, raw):
        return self.load_text(raw if isinstance(raw, str) else raw.decode("utf8", "replace"))


class PdfSource(HeaderTextSource):
    """A redacted email saved as PDF - the format CLA said they will send."""
    channel = "pdf"

    def load(self, raw):
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
        return self.load_text(text)


# ---------------- live Microsoft 365 sources (data arrives as JSON from Microsoft Graph) ----------------
def _local_time(iso_text):
    """Graph gives UTC like 2026-11-12T01:02:03Z. Convert to this computer's local time."""
    from datetime import datetime
    try:
        moment = datetime.fromisoformat((iso_text or "").replace("Z", "+00:00"))
        return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _plain_text(html_text):
    import html
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html_text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", html.unescape(text)).strip()


def _address(entry):
    info = (entry or {}).get("emailAddress", {})
    return f"{info.get('name', '')} <{info.get('address', '')}>".strip()


class GraphMailSource(MessageSource):
    """One Outlook email, as returned by Microsoft Graph."""
    channel = "outlook"

    def load(self, raw):
        self.sender = _address(raw.get("from"))
        self.recipients = ", ".join(_address(r) for r in raw.get("toRecipients", []))
        self.subject = raw.get("subject") or ""
        self.sent_at = _local_time(raw.get("receivedDateTime"))
        self.message_id = raw.get("internetMessageId") or raw.get("id")
        body = raw.get("body") or {}
        content = body.get("content", "")
        self.body = _plain_text(content) if body.get("contentType") == "html" else content.strip()
        return self


class GraphTeamsSource(MessageSource):
    """One Teams chat message, as returned by Microsoft Graph."""
    channel = "teams"

    def load(self, raw):
        message = raw["message"]
        self.sender = ((message.get("from") or {}).get("user") or {}).get("displayName", "")
        self.recipients = raw.get("my_email", "")        # default owner = the person who synced it
        self.sent_at = _local_time(message.get("createdDateTime"))
        self.message_id = "teams-" + str(message.get("id"))
        text = _plain_text((message.get("body") or {}).get("content", ""))
        self.body = re.sub(re.escape(raw.get("tag", "")), "", text, flags=re.IGNORECASE).strip() if raw.get("tag") else text
        self.subject = "Teams: " + self.body.split("\n", 1)[0][:70]
        return self


# Safety banners that Outlook / school mail systems add to the top of external emails.
_BANNER_PATTERNS = [
    re.compile(r"You don't often get email from \S+\.?\s*(Learn why this is important)?", re.I),
    re.compile(r"This email originated from outside of [^.]*\.\s*(Do not click links[^.]*\.)?", re.I),
    re.compile(r"\[?EXTERNAL( EMAIL)?\]?:?\s*", re.I),
]


def _excel_unescape(text):
    """Excel stores control characters as _xHHHH_ (e.g. _x000D_ for a carriage return)."""
    text = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), text)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_mail_banners(text):
    for pattern in _BANNER_PATTERNS:
        text = pattern.sub("", text)
    text = text.replace("\xa0", " ")
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


class ExcelRowSource(MessageSource):
    """One email (or Teams message) written as a row into Excel by Power Automate, or typed by hand.
    The flow now copies EVERY received email, so these need the [TASK] tag before the AI reads them."""
    channel = "outlook"
    needs_tag = True

    def __init__(self, channel="outlook", *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.channel = channel

    def load(self, raw):
        """raw = dict of one row, keys already lower-cased: messageid, received, from, to, subject, body."""
        from datetime import datetime
        self.sender = _excel_unescape(str(raw.get("from") or "")).strip()
        self.recipients = _excel_unescape(str(raw.get("to") or "")).strip()
        self.subject = _excel_unescape(str(raw.get("subject") or "")).strip()
        body = _excel_unescape(str(raw.get("body") or ""))
        self.body = _plain_text(body) if "<" in body and ">" in body else body.strip()
        self.body = _strip_mail_banners(self.body)
        self.message_id = str(raw.get("messageid") or "").strip() or None
        received = raw.get("received")
        if isinstance(received, datetime):                       # Excel gave a real date
            self.sent_at = received.strftime("%Y-%m-%d %H:%M:%S")
        else:                                                    # Power Automate gives text like 2026-11-27T01:02:03Z
            text = str(received or "").strip()
            self.sent_at = _local_time(text) if "T" in text else HeaderTextSource._clean_date(text)
        return self


def source_for_filename(filename):
    """Pick the right class from the file extension."""
    name = filename.lower()
    if name.endswith(".eml"):
        return OutlookSource()
    if name.endswith(".pdf"):
        return PdfSource()
    if "teams" in name:
        return TeamsSource()
    return NoteSource()
