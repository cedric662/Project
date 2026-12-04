"""MEMBER 1 - Email connectors: where "Sync now" gets new mail from.

OOP: EmailConnector is the base class with one method, fetch_new().
  FolderDropConnector  - reads files dropped into data/inbox (used for the PoC and CLA's PDF samples)
  GraphMailConnector   - real Outlook through Microsoft Graph (one folder the user chooses)
  TeamsChatConnector   - Teams chat messages tagged #task, through Microsoft Graph
  ExcelEmailConnector  - an Excel file of emails, filled by a Power Automate flow (no app registration needed)
"""
import os

from ..shared.db import execute
from ..shared.microsoft import GraphError
from .sources import ExcelRowSource, GraphMailSource, GraphTeamsSource, source_for_filename


class EmailConnector:
    name = "base"

    def fetch_new(self):
        """Return a list of loaded MessageSource objects."""
        raise NotImplementedError

    def commit(self):
        """Called after every fetched message was processed. Connectors with a bookmark save it here."""


class FolderDropConnector(EmailConnector):
    name = "folder"

    def __init__(self, folder):
        self.folder = folder

    def fetch_new(self):
        found, self.errors = [], []
        if not os.path.isdir(self.folder):
            return found
        for filename in sorted(os.listdir(self.folder)):
            if filename.lower().endswith(".xlsx") and not filename.startswith("~$"):
                excel = ExcelEmailConnector(os.path.join(self.folder, filename))
                found.extend(excel.fetch_new())
                self.errors.extend(excel.errors)
                continue
            if not filename.lower().endswith((".eml", ".txt", ".pdf")):
                continue
            try:
                with open(os.path.join(self.folder, filename), "rb") as f:
                    found.append(source_for_filename(filename).load(f.read()))
            except Exception as error:          # one bad file must not stop the whole sync
                self.errors.append(f"{filename}: {error}")
        return found


class GraphMailConnector(EmailConnector):
    """Real Outlook, through Microsoft Graph. Reads the person's whole Inbox (folder id "inbox", the default
    after signing in on the Settings page) or ONE folder they chose on the Microsoft 365 page.

    Uses a 'delta query': the first sync returns everything in the folder plus a bookmark (delta link);
    later syncs send the bookmark and get only what is new.
    """
    name = "graph"
    FIELDS = "subject,from,toRecipients,receivedDateTime,body,internetMessageId"

    def __init__(self, client):
        self.client = client
        self.new_delta_link = None

    def fetch_new(self):
        account = self.client.account
        if not account["mail_folder_id"]:
            raise GraphError("Choose which Outlook folder to read first.")
        fresh = f"/me/mailFolders/{account['mail_folder_id']}/messages/delta?$select={self.FIELDS}"
        headers = {"Prefer": 'outlook.body-content-type="text"'}       # ask for plain text, not HTML
        try:
            items, self.new_delta_link = self.client.get_pages(account["mail_delta_link"] or fresh, headers)
        except GraphError:
            if not account["mail_delta_link"]:
                raise
            items, self.new_delta_link = self.client.get_pages(fresh, headers)   # bookmark expired: start over
        found = []
        for item in items:
            if "@removed" in item:
                continue
            source = GraphMailSource().load(item)
            source.mailbox_owner = self.client.user_id
            # Whole Inbox: only [TASK] emails go to the AI. A folder the person fills by hand: everything does.
            source.needs_tag = account["mail_folder_id"] == "inbox"
            found.append(source)
        return found

    def commit(self):
        """Save the bookmark only after the messages were processed, so none are lost on an error."""
        if self.new_delta_link:
            execute("UPDATE ms_accounts SET mail_delta_link = ? WHERE user_id = ?",
                    (self.new_delta_link, self.client.user_id))


class TeamsChatConnector(EmailConnector):
    """Teams chats, through Microsoft Graph. Only messages containing the tag (default "#task") are
    imported - that is how a user picks a message without us reading everything they say."""
    name = "teams"

    def __init__(self, client, tag):
        self.client = client
        self.tag = tag
        self.newest = client.account["teams_since"] or ""

    def fetch_new(self):
        since = self.client.account["teams_since"] or ""
        found = []
        chats, _ = self.client.get_pages("/me/chats?$top=30", max_pages=1)
        for chat in chats:
            data = self.client.get(f"/me/chats/{chat['id']}/messages?$top=20")
            for message in data.get("value", []):
                created = message.get("createdDateTime", "")
                if message.get("messageType") != "message" or created <= since:
                    continue
                self.newest = max(self.newest, created)
                if self.tag.lower() not in ((message.get("body") or {}).get("content", "")).lower():
                    continue
                found.append(GraphTeamsSource().load(
                    {"message": message, "tag": self.tag, "my_email": self.client.account["account_email"]}))
        return found

    def commit(self):
        execute("UPDATE ms_accounts SET teams_since = ? WHERE user_id = ?", (self.newest, self.client.user_id))


class ExcelEmailConnector(EmailConnector):
    """Reads an Excel workbook where each row is one email.

    Made for Power Automate: the flow "When a new email arrives (V3)" -> "Add a row into a table"
    writes rows into an Excel file in OneDrive. OneDrive syncs that file to this PC, and this
    connector reads it. No Microsoft app registration is needed.

    Columns (header row, any order, case ignored): MessageId, Received, From, To, Subject, Body.
    Rows already imported are skipped by MessageId, so the same file can be synced again and again.
    """
    name = "excel"
    REQUIRED = {"from", "body"}           # Teams messages have no subject
    ALIASES = {"message id": "messageid", "internetmessageid": "messageid", "id": "messageid",
               "received time": "received", "receivedtime": "received", "date": "received", "sent": "received",
               "sender": "from", "recipients": "to", "bodypreview": "body", "body preview": "body"}

    def __init__(self, path, channel="outlook", mailbox_owner=None):
        self.path = path
        self.channel = channel            # "teams" for the Teams-messages file
        self.mailbox_owner = mailbox_owner  # the user whose Outlook the flow copies (set on the Capture page)
        self.errors = []

    def fetch_new(self):
        from openpyxl import load_workbook
        if not self.path or not os.path.isfile(self.path):
            self.errors.append(f"Excel file not found: {self.path}")
            return []
        try:
            # OneDrive may be writing the file; read_only avoids locking it.
            sheet = load_workbook(self.path, read_only=True, data_only=True).active
            rows = list(sheet.iter_rows(values_only=True))
        except Exception as error:
            self.errors.append(f"{os.path.basename(self.path)}: could not open ({error}). Close it in Excel and sync again.")
            return []
        if not rows:
            return []
        headers = []
        for cell in rows[0]:
            key = str(cell or "").strip().lower()
            headers.append(self.ALIASES.get(key, key.replace(" ", "")))
        missing = self.REQUIRED - set(headers)
        if missing:
            self.errors.append(f"{os.path.basename(self.path)}: missing column(s) {', '.join(sorted(missing))}. "
                               "Use the headers MessageId, Received, From, To, Subject, Body.")
            return []
        found = []
        for number, row in enumerate(rows[1:], start=2):
            data = dict(zip(headers, row))
            if not str(data.get("body") or "").strip() and not str(data.get("subject") or "").strip():
                continue                                   # blank line
            try:
                source = ExcelRowSource(channel=self.channel).load(data)
                source.mailbox_owner = self.mailbox_owner
                found.append(source)
            except Exception as error:
                self.errors.append(f"{os.path.basename(self.path)} row {number}: {error}")
        return found

