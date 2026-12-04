"""All settings in one place. Change values here (or with environment variables)."""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")

    # SQLite file. For cloud hosting later, point DATABASE at the persistent disk.
    DATABASE = os.environ.get("DATABASE", os.path.join(BASE_DIR, "instance", "cla_tasks.db"))

    # Which design to use. Folder name inside app/themes/. See docs/CHANGING_THE_DESIGN.md
    THEME = os.environ.get("THEME", "trello")      # "trello" or "default"

    # Which AI reads the (redacted) emails. CLA (kickstart Q&A): client data must not go to unapproved AI tools;
    # their AI policy is still being written; on-premises and enterprise options were discussed. So:
    #   "rules" = keyword + date rules only, no AI (default for now: no AI until CLA's policy is decided).
    #   "local" = a model on this PC through Ollama. On-premises: nothing leaves the machine.
    #             Install Ollama, then run:  ollama pull llama3.1
    #             If Ollama isn't running, the rule-based finder is used automatically.
    #   "azure" = Azure OpenAI inside CLA's own Microsoft tenant (enterprise). Only once CLA approves it.
    # Whatever is chosen, the AI only ever sees redacted text ([PERSON_1], [CLIENT_1]...); the real values are
    # put back inside the app afterwards.
    AI_PROVIDER = os.environ.get("AI_PROVIDER", "rules")
    AZURE_OPENAI_ENDPOINT = os.environ.get("AZURE_OPENAI_ENDPOINT", "")
    AZURE_OPENAI_KEY = os.environ.get("AZURE_OPENAI_KEY", "")
    AZURE_OPENAI_DEPLOYMENT = os.environ.get("AZURE_OPENAI_DEPLOYMENT", "")
    OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
    OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")

    # Where "Sync now" looks for emails. Drop .eml / .txt / .pdf files here.
    INBOX_DIR = os.environ.get("INBOX_DIR", os.path.join(BASE_DIR, "data", "inbox"))

    # Excel file that Power Automate fills with emails (see docs/POWER_AUTOMATE_SETUP.md).
    # Point this at the OneDrive-synced copy on your PC, e.g.
    #   C:\\Users\\you\\OneDrive - School\\TaskHub\\TaskHub_Emails.xlsx
    # It can also be set from the Messages page (saved in instance/excel_source.json).
    EMAIL_EXCEL_PATH = os.environ.get("EMAIL_EXCEL_PATH", "")

    # Auto sync: while anyone has the site open, new emails / calendar events are pulled in this often.
    # Set to 0 to switch it off and use the Sync now button only.
    AUTO_SYNC_SECONDS = int(os.environ.get("AUTO_SYNC_SECONDS", "180"))

    # The real (unredacted) email text is kept this many days so the sender / recipients can read it
    # in the Inbox, then deleted. Tasks and the redacted text stay. 0 = never keep the real text.
    ORIGINAL_RETENTION_DAYS = int(os.environ.get("ORIGINAL_RETENTION_DAYS", "7"))

    # Every received email lands in the Inbox, but only emails with this tag in the subject (or replies in a
    # thread that already has a task) go to the AI. Others wait for someone to click "Send to Task Hub".
    TASK_TAG = os.environ.get("TASK_TAG", "[TASK]")

    CHECK_IN_DAYS = 2          # default days between status check-ins
    WEEKLY_CAPACITY_HOURS = 40  # used by the workload bar
    CSRF_ENABLED = True

    # ---- Microsoft 365 (Outlook mail, Teams chats, Outlook Calendar). See docs/CONNECT_MICROSOFT.md
    # Leave MS_CLIENT_ID empty to switch all of this off; the rest of the app still works.
    MS_CLIENT_ID = os.environ.get("MS_CLIENT_ID", "")
    MS_CLIENT_SECRET = os.environ.get("MS_CLIENT_SECRET", "")
    MS_TENANT = os.environ.get("MS_TENANT", "common")        # "common" = any school/work or personal account
    MS_ENABLE_TEAMS = os.environ.get("MS_ENABLE_TEAMS", "0") == "1"   # off: NYP accounts have no Teams licence. Set 1 for CLA
    MS_MAIL_FOLDER = "Task Hub"      # Outlook folder that Sync reads. Only mail you move here is imported.
    TEAMS_TAG = "#task"              # only Teams chat messages containing this tag are imported
    MS_TIMEZONE = "Singapore Standard Time"
    CALENDAR_EVENT_HOUR = 9          # task deadlines appear in the calendar at 9:00 on the due date
    MEETING_ALERT_MINUTES = 15       # pop-up this many minutes before an Outlook meeting
