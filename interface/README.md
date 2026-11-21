# DevSetLabel

Local keyboard labelling app for `data/dev_en.csv`. Python standard library only, works offline.

## Run
Double-click `run.bat`. A browser tab opens at http://127.0.0.1:8765/ (another port if that one is busy; the console prints the URL). Enter an annotator ID (not your name) and start labelling.

## Keys
`1` faithful, `2` hallucination, `3` uncertain (saves, then jumps to the next unlabelled item). `Left`/`Right` previous/next, `U` next unlabelled, `C` comment box, `Esc` leave comment (re-saves a changed comment on a labelled item), `G` guideline panel.

## Files
- Autosave: `data/labels.jsonl` (one line per label, fsynced; last record per item wins).
- Annotator: `data/session.json`.
- Export (button in the app, only when all items are labelled): `data/export/dev_en.csv` and `data/export/manifest.json`.

Send `data/export/dev_en.csv`. Never edit it (or `data/dev_en.csv`) by hand or in Excel.

## Resume
Close the window any time and run `run.bat` again; all labels are still there.

## Tests
From this folder, with the project's venv:

    ..\..\Code\detector-robustness\.venv\Scripts\python.exe -m pytest tests/unit tests/integration tests/regression -q
    node --test tests/js/logic.test.mjs
    set DEVLABEL_SYSTEM=1
    ..\..\Code\detector-robustness\.venv\Scripts\python.exe -m pytest tests/system -q

## v2 look and feel
Dark navy glass theme, centred console with the guideline split into rules (left) and worked examples (right); `G` or the button hides/shows both (below 1200 px they stack under the console). Conversation is shown as a chat, the reply to judge is the highlighted last bot bubble. Milestone toasts (10, 25, 50, 100, 150, 200, and the final item) and a neutral quip every 15 saves; messages never mention labels. Motion respects `prefers-reduced-motion`.
