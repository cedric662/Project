"""In-app notifications (the pop-ups). CLA asked for pop-ups instead of more emails."""
from .db import execute


def notify(user_id, message, link=None):
    if user_id:
        execute("INSERT INTO notifications (user_id, message, link) VALUES (?, ?, ?)",
                (user_id, message, link))
