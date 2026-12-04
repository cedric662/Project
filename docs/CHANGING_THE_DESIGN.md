# Changing the web design

The current look is a **temporary theme**. The design is kept apart from the features so it can be
replaced without touching any member's code.

## Themes included

| Theme | Look | Set in `config.py` |
| --- | --- | --- |
| `trello` (current) | Teams-style left rail and purple accent, with a Trello-style board: grey lists, white cards with labels and avatars | `THEME = "trello"` |
| `default` | Plain navy and white | `THEME = "default"` |

To change colours in the `trello` theme, edit the variables at the top of
`app/themes/trello/static/theme.css`: `--th-accent` (buttons, links), `--th-rail` (left bar) and
`--th-board` (board background; try `#0c66e4` blue or `#1f845a` green).

## Where the design lives

```
app/themes/default/
├── templates/
│   ├── layout.html       the page frame: <head>, navbar, flash messages, footer scripts
│   ├── components.html   reusable pieces (badges, task card, page header, CSRF field)
│   └── error.html        400 / 403 / 404 page
└── static/
    └── theme.css         every colour and spacing rule
```

Every feature page starts with these two lines and nothing else about design:

```jinja
{% extends "layout.html" %}
{% import "components.html" as ui %}
```

`config.py` has `THEME = "default"`. `app/__init__.py` tells Flask to look for `layout.html` and
`components.html` in `app/themes/<THEME>/templates/` first. CSS is served from `/theme/<file>`.

## Make a new design in 4 steps

1. Copy the folder `app/themes/default` to `app/themes/cla`.
2. Edit `app/themes/cla/static/theme.css`. Start with the variables at the top:
   ```css
   :root { --th-brand: #1f3a5f; --th-page: #f4f6f9; --th-card: #ffffff; ... }
   ```
3. Edit `app/themes/cla/templates/layout.html` for the navbar, logo and fonts.
4. In `config.py` set `THEME = "cla"` (or run with the environment variable `THEME=cla`). Restart.

To go back, set `THEME = "default"`. Both themes can sit side by side.

## Rules so a new theme does not break features

Keep these in `layout.html`:

| Keep | Why |
| --- | --- |
| `{% block title %}`, `{% block content %}`, `{% block scripts %}` | Every page fills them |
| `<meta name="csrf-token" content="{{ csrf_token() }}">` | `kanban.js` reads it |
| `<div id="toast-area">` and `<span id="unread-badge">` | `notifications.js` writes to them |
| The flash messages loop | Every form reports success and errors through it |
| The Bootstrap 5 CSS and JS links | Pages use Bootstrap grid, tables, forms, alerts and toasts |

Keep these macros in `components.html` (you may change what they output):
`csrf`, `page_header`, `status_badge`, `priority_badge`, `flag_badges`, `due`, `task_card`.

Keep these class names, because the scripts look for them:
`th-column` (with `data-status`), `th-column-body`, `th-task-card` (with `data-task-id`), `th-drop-target`.

## Linking a design from Figma or a designer

A designer's HTML/CSS goes into the new theme folder: their page frame becomes `layout.html`, their
stylesheet becomes `theme.css` (or is linked from `layout.html`), and their card and badge markup goes
into the macros in `components.html`. The feature pages then pick it up automatically.
