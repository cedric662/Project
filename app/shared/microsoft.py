"""Talking to Microsoft 365 (Outlook mail, Teams chats, Outlook Calendar) through Microsoft Graph.

Shared by Member 1 (mail + Teams sync) and Member 3 (calendar + meeting pop-ups).

How login works (OAuth "authorization code" flow, handled by Microsoft's msal library):
  1. start_login()   -> we send the user to Microsoft's sign-in page
  2. the user signs in and agrees to the permissions
  3. finish_login()  -> Microsoft sends back a code, msal swaps it for tokens
  4. tokens are saved in ms_accounts.token_cache; GraphClient refreshes them when they expire

We only ask for DELEGATED permissions: the app can do what that one signed-in user can do, nothing more.
"""
import json
import os
import re

import msal
import requests
from flask import current_app

from .db import execute, query

GRAPH = "https://graph.microsoft.com/v1.0"


class GraphError(Exception):
    """Anything that goes wrong talking to Microsoft. The message is safe to show the user."""


# ---------------- one-time setup (done once by an admin, in the app) ----------------
def _settings_file():
    """Kept in the instance/ folder: next to the database, never committed to GitHub."""
    return os.path.join(os.path.dirname(current_app.config["DATABASE"]), "microsoft.json")


def credentials():
    """The app registration details: from environment variables if set, else from the setup page."""
    config = current_app.config
    if config.get("MS_CLIENT_ID") and config.get("MS_CLIENT_SECRET"):
        return {"client_id": config["MS_CLIENT_ID"], "client_secret": config["MS_CLIENT_SECRET"],
                "tenant": config.get("MS_TENANT") or "common", "source": "environment"}
    try:
        with open(_settings_file(), encoding="utf8") as f:
            saved = json.load(f)
        if saved.get("client_id") and saved.get("client_secret"):
            return {**saved, "tenant": saved.get("tenant") or "common", "source": "setup page"}
    except (OSError, ValueError):
        pass
    return None


def validate_credentials(client_id, client_secret, tenant):
    errors = []
    guid = r"[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
    if not re.fullmatch(guid, client_id):
        errors.append("Application (client) ID must look like 1a2b3c4d-1234-1234-1234-1a2b3c4d5e6f.")
    if not 8 <= len(client_secret) <= 200:
        errors.append("Paste the client secret VALUE (not the secret ID).")
    if not re.fullmatch(rf"common|organizations|consumers|{guid}|[\w.-]+\.[a-zA-Z]{{2,}}", tenant):
        errors.append("Tenant must be 'common', a tenant ID or a domain like school.edu.sg.")
    return errors


def save_credentials(client_id, client_secret, tenant):
    with open(_settings_file(), "w", encoding="utf8") as f:
        json.dump({"client_id": client_id, "client_secret": client_secret, "tenant": tenant}, f)


def clear_credentials():
    try:
        os.remove(_settings_file())
    except OSError:
        pass


def is_configured():
    return credentials() is not None


def scopes():
    # Mail.ReadWrite (not just Mail.Read) so the app can create the "Task Hub" folder for the user.
    wanted = ["User.Read", "Mail.ReadWrite", "Calendars.ReadWrite"]
    if current_app.config.get("MS_ENABLE_TEAMS"):
        wanted.append("Chat.Read")
    return wanted


def get_account(user_id):
    return query("SELECT * FROM ms_accounts WHERE user_id = ?", (user_id,), one=True)


def _msal_app(cache=None):
    details = credentials()
    return msal.ConfidentialClientApplication(
        details["client_id"], client_credential=details["client_secret"],
        authority=f"https://login.microsoftonline.com/{details['tenant']}", token_cache=cache)


# ---------------- sign-in ----------------
def start_login(redirect_uri):
    """Returns the 'flow' dict. Keep it in the session and send the user to flow['auth_uri']."""
    return _msal_app().initiate_auth_code_flow(scopes(), redirect_uri=redirect_uri)


def finish_login(flow, query_args, user_id):
    """Called on the callback URL. Saves the tokens for this user and returns their Microsoft email."""
    cache = msal.SerializableTokenCache()
    try:
        result = _msal_app(cache).acquire_token_by_auth_code_flow(flow, dict(query_args))
    except ValueError:
        raise GraphError("The sign-in could not be completed. Please try connecting again.")
    if "error" in result:
        raise GraphError(result.get("error_description", result["error"]).split("\n")[0][:300])
    claims = result.get("id_token_claims", {})
    email = claims.get("preferred_username") or claims.get("email") or "Microsoft account"
    execute("DELETE FROM ms_accounts WHERE user_id = ?", (user_id,))
    execute("INSERT INTO ms_accounts (user_id, account_email, token_cache) VALUES (?,?,?)",
            (user_id, email, cache.serialize()))
    return email


def disconnect(user_id):
    execute("DELETE FROM ms_accounts WHERE user_id = ?", (user_id,))


# ---------------- calling Graph ----------------
class GraphClient:
    """Makes Graph calls as one connected user:  GraphClient.for_user(user_id).get("/me/messages")"""

    def __init__(self, user_id, account):
        self.user_id = user_id
        self.account = account

    @classmethod
    def for_user(cls, user_id):
        """Returns a client, or None if Microsoft is switched off or this user has not connected."""
        if not user_id or not is_configured():
            return None
        account = get_account(user_id)
        return cls(user_id, account) if account else None

    def _token(self):
        cache = msal.SerializableTokenCache()
        cache.deserialize(self.account["token_cache"])
        app = _msal_app(cache)
        accounts = app.get_accounts()
        result = app.acquire_token_silent(scopes(), account=accounts[0]) if accounts else None
        if cache.has_state_changed:                      # msal refreshed the token: save the new one
            execute("UPDATE ms_accounts SET token_cache = ? WHERE user_id = ?", (cache.serialize(), self.user_id))
        if not result or "access_token" not in result:
            raise GraphError("Your Microsoft connection expired. Disconnect and connect again.")
        return result["access_token"]

    def request(self, method, url, json=None, headers=None):
        if not url.startswith("https://"):
            url = GRAPH + url
        all_headers = {"Authorization": "Bearer " + self._token(), **(headers or {})}
        try:
            response = requests.request(method, url, json=json, headers=all_headers, timeout=20)
        except requests.RequestException:
            raise GraphError("Could not reach Microsoft. Check your internet connection.")
        if response.status_code == 204:
            return None
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            error = data.get("error", {})
            raise GraphError(f"Microsoft said: {error.get('message') or response.status_code} "
                             f"({error.get('code', 'error')})")
        return data

    def get(self, url, headers=None):
        return self.request("GET", url, headers=headers)

    def post(self, url, json):
        return self.request("POST", url, json=json)

    def patch(self, url, json):
        return self.request("PATCH", url, json=json)

    def delete(self, url):
        return self.request("DELETE", url)

    def get_pages(self, url, headers=None, max_pages=20):
        """Graph returns long lists in pages. Follows @odata.nextLink and returns (all items, delta link)."""
        items, delta_link = [], None
        for _ in range(max_pages):
            data = self.get(url, headers=headers)
            items.extend(data.get("value", []))
            delta_link = data.get("@odata.deltaLink", delta_link)
            url = data.get("@odata.nextLink")
            if not url:
                break
        return items, delta_link
