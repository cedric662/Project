"""MEMBER 1 - Redaction gate.

Every message passes through Redactor.redact() BEFORE any AI sees it.
Sensitive values are swapped for tokens like [CLIENT_1]; the real values
stay in our own database and are swapped back after the AI replies.
"""
import re

from ..shared.db import query


class RedactionResult:
    def __init__(self, text, mapping):
        self.text = text            # safe text with tokens
        self.mapping = mapping      # {"[CLIENT_1]": "Northwind Trading", ...}  never leaves our app

    def counts(self):
        """'CLIENT:1, AMOUNT:2' - what was masked, without the values (for the audit trail)."""
        totals = {}
        for token in self.mapping:
            kind = token.strip("[]").rsplit("_", 1)[0]
            totals[kind] = totals.get(kind, 0) + 1
        return ", ".join(f"{k}:{v}" for k, v in sorted(totals.items()))

    def restore(self, text):
        """Put the real values back into text that came out of the AI: [PERSON_1] -> Aly Tan.
        Models sometimes change a token slightly ("PERSON_1", "[person 1]", "PERSON1"), so those are matched too.
        Longest tokens first, so [PERSON_10] is never read as [PERSON_1] + "0"."""
        if not text:
            return text
        for token in sorted(self.mapping, key=len, reverse=True):
            kind, number = token.strip("[]").rsplit("_", 1)
            core = re.escape(kind) + r"[\s_]?" + re.escape(number)
            loose = re.compile(r"\[\s*" + core + r"\s*\]|(?<!\w)" + core + r"(?!\d)", re.I)
            text = loose.sub(lambda _m, value=self.mapping[token]: value, text)
        return text


class Redactor:
    # (label, regex). Order matters: NRIC before UEN, ACCT before PHONE.
    EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    PATTERNS = [
        ("NRIC", r"\b[STFGM]\d{7}[A-Z]\b"),
        ("UEN", r"\b(?:\d{8,9}[A-Z]|[TSR]\d{2}[A-Z]{2}\d{4}[A-Z])\b"),
        ("AMOUNT", r"(?:S\$|SGD\s?|USD\s?|\$)\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:k|m|million|thousand)\b)?"),
        ("ACCT", r"\b\d{3}-\d{5,6}-\d{1,3}\b"),
        ("PHONE", r"(?<![\d-])(?:\+65[\s-]?)?[689]\d{3}[\s-]?\d{4}(?![\d-])"),
    ]
    # Date of birth: only the date after words like "DOB" is masked. Normal deadlines must stay readable.
    DOB = r"(?i)\b(?:DOB|D\.O\.B\.|date of birth|born on|born)\b[:\s]+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})"
    # After redaction none of these may remain. If one does, the message is blocked (fail closed).
    LEAK_CHECKS = [("NRIC", r"\b[STFGM]\d{7}[A-Z]\b"), ("EMAIL", r"[\w.+-]+@[\w-]+\.[\w-]+")]

    def __init__(self, terms=None):
        # terms = [(label, text)] of names to hide, e.g. ("CLIENT", "Northwind Trading")
        self.terms = sorted(terms or [], key=lambda t: len(t[1]), reverse=True)   # longest first

    @classmethod
    def from_database(cls, extra_people=()):
        """Build the name list from what the firm already knows: clients, staff, custom rules.
        extra_people = names from this message's From/To lines (e.g. the client's contact)."""
        terms = [("PERSON", name) for name in extra_people]
        for row in query("SELECT client_name FROM engagements"):
            terms.append(("CLIENT", row["client_name"]))
        for row in query("SELECT name FROM users WHERE role != 'admin'"):
            terms.append(("PERSON", row["name"]))
            terms.append(("PERSON", row["name"].split()[0]))       # first name on its own
        for row in query("SELECT term, label FROM redaction_rules"):
            terms.append((row["label"], row["term"]))
        return cls(terms)

    def redact(self, text):
        mapping = {}      # token -> original
        seen = {}         # (label, original lowercased) -> token, so the same value gets the same token
        counters = {}

        def token_for(label, value):
            key = (label, value.lower())
            if key not in seen:
                counters[label] = counters.get(label, 0) + 1
                seen[key] = f"[{label}_{counters[label]}]"
                mapping[seen[key]] = value
            return seen[key]

        # Emails first, so a client name inside an address (john@northwind.com) is hidden with it.
        text = re.sub(self.EMAIL, lambda m: token_for("EMAIL", m.group(0)), text)

        for label, term in self.terms:
            if len(term) < 3:
                continue
            pattern = r"(?<!\w)" + re.escape(term) + r"(?!\w)"
            text = re.sub(pattern, lambda m, lab=label: self._full_name_token(m, lab, token_for), text,
                          flags=re.IGNORECASE)

        text = re.sub(self.DOB, lambda m: m.group(0).replace(m.group(1), token_for("DOB", m.group(1))), text)
        for label, pattern in self.PATTERNS:
            text = re.sub(pattern, lambda m, lab=label: token_for(lab, m.group(0)), text)
        return RedactionResult(text, mapping)

    def _full_name_token(self, match, label, token_for):
        """'Aly' and 'Aly Associate' should become the same [PERSON_n] token."""
        value = match.group(0)
        if label == "PERSON":
            for other_label, term in self.terms:
                if other_label == "PERSON" and term.lower().split()[0] == value.lower().split()[0] and " " in term:
                    return token_for("PERSON", term)
        return token_for(label, value)

    @classmethod
    def find_leaks(cls, redacted_text):
        return [label for label, pattern in cls.LEAK_CHECKS if re.search(pattern, redacted_text)]
