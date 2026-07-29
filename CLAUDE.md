# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-file desktop GUI tool (`cv_extractor.py`) that scans a Google Takeout `.mbox` export, finds email attachments that look like CVs/resumes, and saves them to an output folder. No API keys, OAuth, or network access required — everything runs locally against the mbox file.

## Commands

```bash
pip install -r requirements.txt   # customtkinter (GUI toolkit)
python cv_extractor.py            # launch the app
```

There is no build step, linter, or test suite configured in this repo.

## Architecture

The whole app lives in `cv_extractor.py` and is split into two independent pieces:

- **`CVExtractor`** — the extraction logic, decoupled from the GUI. Takes an mbox path + output dir and a `on_progress` callback for streaming log lines. `run()` iterates every message via Python's `mailbox`/`email` modules, walks each message's MIME parts, and for each attachment:
  1. Filters by extension/MIME type (`CV_EXTENSIONS` / `CV_MIME_TYPES`).
  2. Applies a keyword heuristic (`_is_likely_cv`) against the filename + email subject using `CV_KEYWORDS`. This is the "strict mode" check — the GUI can bypass it by monkeypatching `_is_likely_cv` to always return `True`.
  3. Dedupes by SHA-256 hash of the payload (`seen_hashes`) so the same attachment forwarded across threads is only saved once.
  4. Writes the file as `{sender}_{original_filename}`, resolving collisions with a numeric suffix.
  5. Records metadata (filename, sender, subject, date, hash, size) and dumps it all to `extraction_history.json` in the output folder when the run finishes.

  Note: `CONTENT_KEYWORDS` is defined but not currently used anywhere — content-based scoring isn't wired up yet, only filename/subject matching is.

- **`App`** — a `customtkinter` window wiring up file pickers (mbox input, output folder), a strict-mode checkbox, and a log/progress view. Extraction runs on a background `threading.Thread` so the Tk mainloop stays responsive; progress lines are marshalled back to the UI thread via `self.after(0, ...)`.
