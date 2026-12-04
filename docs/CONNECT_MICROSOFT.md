# Connect Outlook, Teams and Outlook Calendar

The app talks to Microsoft 365 through **Microsoft Graph**. Before anyone can click "Connect", one person
registers the app with Microsoft once (free) and puts two values in the environment.

> **Status:** this code is tested only against a fake Microsoft in `tests/`. It has not been run against a
> real account yet. Expect to fix small things the first time.

## Part 1: register the app (once, about 10 minutes)

1. Go to https://entra.microsoft.com and sign in.
   - **Try your school account first.** Many schools stop students from registering apps. If you see
     "You do not have access" or the button is greyed out, sign in with a **personal Microsoft account**
     (outlook.com) instead. The app you register there can still let school accounts sign in.
2. Open **App registrations** -> **New registration**.
   - Name: `CLA Task Hub (test)`
   - Supported account types: **Accounts in any organizational directory and personal Microsoft accounts**
   - Redirect URI: platform **Web**, value exactly `http://localhost:5000/microsoft/callback`
   - Click **Register**.
3. On the Overview page copy the **Application (client) ID**.
4. Open **Certificates & secrets** -> **New client secret** -> Add. Copy the **Value** now (it is shown once).
5. Open **API permissions** -> **Add a permission** -> **Microsoft Graph** -> **Delegated permissions**. Add:
   - `User.Read` (already there)
   - `Mail.ReadWrite` (read mail, and create the "Task Hub" folder for the user)
   - `Calendars.ReadWrite`
   - `Chat.Read` (for Teams; skip it if you set `MS_ENABLE_TEAMS=0`)

   Do not click "Grant admin consent". Each user agrees for their own account when they connect.

## Part 2: paste the two values into the app (once)

1. Run the app and log in as a **director or IT admin** (e.g. `dana.wong@cla.test`).
2. Open Capture -> **Microsoft 365**. Paste the Application (client) ID and the client secret value. Save.

That is all. The values are stored in `instance/microsoft.json` on the computer running the app (that folder
is in `.gitignore`, so it never goes to GitHub). No terminal commands are needed.

For cloud hosting later, set the environment variables `MS_CLIENT_ID` and `MS_CLIENT_SECRET` instead;
they take priority over the file.

Because the database has new tables, run `python seed.py` once first if you used an older copy of the project.

**After this, every other user only does one thing:** click "Connect Microsoft account" and sign in. They also
get a notification inviting them the next time they log in. Their "Task Hub" mail folder is created for them.

## Part 3: connect and test

1. Open **http://localhost:5000** (use the word `localhost`, not `127.0.0.1`) and log in, e.g. as Mei.
2. Capture -> **Microsoft 365** -> **Connect Microsoft account**. Sign in with your school email and accept.
3. **Outlook:** a folder named `Task Hub` now exists in your mailbox. Send yourself an email such as
   "Hi Aly, please send the bank listing by Friday" and move it into that folder. Back in the app click
   **Sync Outlook now**, then look at the Review queue.
4. **Teams:** in any Teams chat send `#task Hi Aly, please reconcile the listing by 20 Nov`.
   Click **Sync Teams now**.
5. **Calendar:** log in as the user who connected, open a task you own that has a deadline, and click
   **Add deadline to Outlook Calendar**. Check Outlook: an event at 9:00 on the due date with a 15-minute reminder.
   After that, confirming or changing tasks you own updates the calendar by itself.
6. **Meeting pop-up:** create an Outlook meeting 10 minutes from now and keep the app open. A pop-up appears.

## If it does not work

| What you see | Likely cause | Fix |
| --- | --- | --- |
| "Need admin approval" on the Microsoft page | Your school blocks users from approving apps, often because of `Chat.Read` | Start the app with `set MS_ENABLE_TEAMS=0` then `python run.py`, and connect again. If it is still blocked, the school blocks all third-party apps: test with a personal outlook.com account (mail and calendar work, Teams chats do not) |
| "redirect URI does not match" | The URI in the registration differs from the one the app sends | It must be exactly `http://localhost:5000/microsoft/callback`, platform Web |
| "The sign-in expired" | You started on `127.0.0.1` and came back on `localhost` | Always use `http://localhost:5000` |
| Sync says 0 new tasks | The email is not in the chosen folder, or was already imported | Move the email into the folder; check the Capture page import log |
| "Your Microsoft connection expired" | Token could not be refreshed | Disconnect and connect again |
| Teams sync fails with Forbidden | `Chat.Read` not granted | Add the permission, disconnect, connect again |

## How it works (for the code review)

- **Delegated permissions:** the app acts as the signed-in user and can only reach what that user can.
  It never sees the password; Microsoft gives it tokens (`app/shared/microsoft.py`).
- **Least privilege:** Outlook sync reads **one folder** the user chooses. Teams sync imports only chat
  messages containing **#task**. Both tags and folder name are in `config.py`.
- **Delta bookmark:** the first Outlook sync returns everything in the folder plus a bookmark. Later syncs
  send the bookmark and get only new mail (`GraphMailConnector`).
- **Same pipeline:** live messages go through the same redaction, task finder and review queue as the
  sample files. Only the connector differs.
- **Calendar:** `app/member3_board/calendar.py` creates, moves and removes the deadline event when a task changes.
