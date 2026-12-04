# CLA Task Hub

A Flask + SQLite web app that turns Outlook emails, Teams messages and meeting notes into one
tracked task list, for the CLA Asia problem statement (more efficient and timely follow-up on tasks).

## Run it (Windows)

Easiest: double-click **run.bat**. It sets everything up the first time, starts the site and opens
your browser. Close the window to stop it.

Or by hand:

```
cd Downloads\cla-task-hub
py -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

Open http://localhost:5000. The first run builds the database and loads demo data.

| Log in as | Email | Password |
| --- | --- | --- |
| Manager | mei.lim@cla.test | password123 |
| Manager (second) | arjun.rao@cla.test | password123 |
| Associate | aly.tan@cla.test | password123 |
| Senior associate | sam.koh@cla.test | password123 |
| Director | dana.wong@cla.test | password123 |
| IT admin | ada.ng@cla.test | password123 |

**Inbox** (left rail) shows every synced email, Teams message and note in an Outlook-style layout,
with a Calendar tab for your meetings. While the site is open it syncs by itself every 3 minutes
(change `AUTO_SYNC_SECONDS` in `config.py`, or set it to 0 to switch it off).

**Settings** (left rail, above Log out): *Sign in with Microsoft* reads your own Inbox and Calendar directly
(needs an Entra app, see `docs/CONNECT_MICROSOFT.md`). Once you sign in, the Power Automate files are skipped
for your mailbox. Open the site as http://localhost:5000 for Microsoft sign-in (run.bat does this).

**First thing to try:** log in as Mei, open **Capture**, click **Sync now**. The sample emails in
`data/inbox` become suggested tasks. Then open **Review queue** and confirm them.

Other commands:

```
python seed.py          # wipe the database and reload the demo data
python -m pytest -q     # run the automated tests (37 tests)
```

## Who owns what

| Folder | Member | Feature |
| --- | --- | --- |
| `app/member1_capture/` | Member 1 | Login and users, message import, redaction, task finder, Sync now, Outlook and Teams sync |
| `app/member2_review/` | Member 2 | Review queue (ATS step), task page, task chat, handovers |
| `app/member3_board/` | Member 3 | Board, dashboard, Today's focus, priority, milestones, check-ins, pop-ups, Outlook Calendar, reminders |
| `app/member4_engagements/` | Member 4 | Engagements, team members, search, Excel import and export |
| `app/shared/` | Everyone | Database helper, login guards, User classes, Task class, notifications |
| `app/themes/default/` | Everyone | The temporary design (see docs/CHANGING_THE_DESIGN.md) |

Read these in order:

1. `docs/HOW_IT_WORKS.md` - the whole system in one page
2. `docs/MEMBER_1_GUIDE.md` to `docs/MEMBER_4_GUIDE.md` - your own part
3. `docs/CHANGING_THE_DESIGN.md` - how to swap the web design
4. `docs/CONNECT_MICROSOFT.md` - connect Outlook, Teams and Outlook Calendar
5. `docs/TEST_CHECKLIST.md` - everything to test by hand
6. `docs/NOT_BUILT_YET.md` - what is still a placeholder, and the cloud plan

## Project layout

```
cla-task-hub/
├── run.py              start the site
├── seed.py             demo data
├── config.py           all settings (theme, AI provider, database path)
├── requirements.txt
├── app/
│   ├── __init__.py     app factory: registers each member's Blueprint
│   ├── schema.sql      every table
│   ├── shared/         code everyone uses
│   ├── member1_capture/
│   ├── member2_review/
│   ├── member3_board/
│   ├── member4_engagements/
│   ├── static/js/      behaviour scripts (drag and drop, pop-ups)
│   └── themes/default/ layout.html, components.html, theme.css
├── data/inbox/         temporary sample emails (made up)
├── docs/               guides
└── tests/              automated tests
```
