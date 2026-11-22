# Dialogue Annotation Platform

Web app where annotators log in, pick their languages and label model replies as
**faithful**, **hallucination** or **uncertain** against a knowledge snippet. Labels go to
Supabase (or a local SQLite file when Supabase is not configured). Admins see progress and
download exports that the detector-robustness pipeline imports directly.

## Run locally

1. Install the requirements once (Python 3.11+): `pip install -r ../requirements.txt`
2. Double-click `run.bat`, or from this folder: `python app.py`
3. Open http://127.0.0.1:8765/ (the console prints the URL; another port is used if 8765 is busy).
   Sign up, pick your languages, start labelling.

Flags: `--data DIR` (default `../data`), `--port N` (or env `PORT`), `--host H` (or env `HOST`),
`--no-browser`, `--make-admin USERNAME` (grant admin, then exit).

## Storage: Supabase or local

- **Supabase**: copy `.env.example` to `.env` here and fill in `SUPABASE_URL` and `SUPABASE_KEY`
  (Dashboard -> Project Settings -> API; use the secret/service key, server side only).
  `.env` is gitignored: never commit it. Create the tables once by running `supabase_schema.sql`
  in the Supabase SQL editor, then check the connection with `python check_supabase.py`.
- **Local**: with no `.env`, users and labels live in `data/users.db` and `data/labels.db`.

If Supabase does not confirm a save, the app retries, keeps the label in
`data/pending_labels.jsonl` and resends it until Supabase accepts it; the top bar shows
"Not saved to server yet, retrying (N)" until then. Never delete that file while it has lines.
If Supabase cannot be read, the app says "storage unavailable" instead of showing an empty workspace.

## Data sheets

| File | Picker entry | Required |
|---|---|---|
| `data/dev_en.csv` | English (dev), code `en_dev` | yes |
| `data/pilot_en.csv` | English (pilot), code `en_pilot` | no |

Both come from the pipeline (`scripts/export_dev_sheet.py --role dev|pilot` in detector-robustness)
with columns `item_id, language, knowledge, history, reply`. Item IDs must not repeat across sheets.
Never edit a sheet by hand or in Excel. `data/.gitattributes` keeps `pilot_en.csv` byte-for-byte;
add new sheets there too.

## Languages

The picker reads the Supabase `languages` table (`code, name, native_name`); edit that table to
change the list. Without Supabase, or if the table is empty or unreachable, it uses
`DEFAULT_LANGUAGES` in `auth.py`: English, English (dev), English (pilot), Urdu, Finnish, Polish,
German, Spanish, Dutch, Arabic, Hindi, Bengali, Nepali, Croatian.
Choosing a language shows its items; "English" covers both English sheets. If no item matches the
chosen languages, all items are shown (and the export counts all of them).

## Labelling

Keys: `1` faithful, `2` hallucination, `3` uncertain (saves, moves to the next unlabelled item),
`Left`/`Right` previous/next, `U` next unlabelled, `C` comment box, `Esc` leave the comment box,
`G` guideline (hides/shows the side panel on wide screens, jumps to it on phones).

The guide on the right is the short version; "Full guide (PDF)" in the top bar and in the guide
opens the full annotation guide. Light/dark mode: the sun/moon button (top right), remembered per
browser. Milestone toasts and short break reminders appear as you go; they never mention labels.

## Admin

Grant admin with `python app.py --make-admin USERNAME` (uses Supabase if `.env` is set), then open
`/admin`. Exports:

- **dev_en.csv / pilot_en.csv**: all annotators, one sheet each. Drop these into the pipeline's
  `handoff/inbox/` as they are (the pipeline rejects a file mixing both sheets).
- **Export All (CSV)** and per-user **CSV**: everything, for backups.

Annotators can also download their own labels with the Export button (only their languages count).
Back up an export after every labelling session.

## Deploy (Railway)

`railway.toml` runs `python interface/app.py --no-browser` and checks `/api/languages`.
Set `SUPABASE_URL`, `SUPABASE_KEY` (and `HOST=0.0.0.0`) as Railway variables; Railway sets `PORT`.
The sheets in `data/` are deployed with the repo.

## Tests

From this folder (tests never touch Supabase: `tests/conftest.py` switches it off):

    python -m pytest tests/unit tests/integration tests/regression -q
    node --test tests/js/logic.test.mjs

System test (real Chrome or Edge, Node on PATH):

    set DEVLABEL_SYSTEM=1
    set DEVLABEL_REPO=<path to detector-robustness>
    python -m pytest tests/system -q

`DEVLABEL_REPO` lets the export tests import the labels with the pipeline's own code.
