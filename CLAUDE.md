# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A desktop GUI tool that finds email attachments looking like CVs/resumes and saves them to an output folder. Two message sources:

- **Local `.mbox`** — a Google Takeout export read from disk. Fully offline, no setup, no credentials.
- **Gmail** — live, over the official Gmail API with OAuth 2.0. Requires a one-time Google Cloud setup (see `README_GMAIL_SETUP.md`).

## Commands

```bash
pip install -r requirements.txt   # customtkinter + google-api-python-client, google-auth-oauthlib, google-auth-httplib2
python cv_extractor.py            # launch the app
python gmail_auth.py              # smoke-test the OAuth flow on its own
```

There is no build step, linter, or test suite configured in this repo.

## Architecture

Three modules:

### `sources.py` — where messages come from

Defines the abstraction that decouples extraction from transport:

- `MailMessage` (subject/sender/date/attachments) and `Attachment` (filename, content_type, `fetch`).
- `MessageSource` — a `typing.Protocol` (structural interface): anything with `messages()` and `count()`.
- `MboxSource` — wraps `mailbox`/`email`, walking MIME parts. Holds a file handle, so `close()` must be called (Windows locks the file otherwise); `CVExtractor.run()` does this in a `finally`.
- `GmailSource` — pages `users().messages().list` with a Gmail search query, then `messages().get(format="full")` per id. Handles both attachment shapes: inline `body.data` for small files, and a second `attachments().get` call for large ones. Gmail returns **base64url**, decoded via `_decode_b64url` which also repairs missing padding.

**`Attachment.fetch` is deliberately lazy.** Under Gmail each attachment body is a separate request costing 20 quota units, so `CVExtractor` applies every cheap filter before calling it. Preserve this ordering.

All Gmail API calls go through `_execute()`, which retries with exponential backoff on 429/5xx and `rateLimitExceeded`.

### `gmail_auth.py` — OAuth only

`get_credentials()` implements the desktop installed-app flow: load `token.json` → refresh if stale → otherwise `InstalledAppFlow.run_local_server(port=0)`, which **blocks on a browser window**, so it must never run on the UI thread.

`gmail.readonly` is a Google *restricted* scope, so the app stays in Testing mode and Google expires the refresh token every 7 days. The `except RefreshError` branch treats this as routine: it discards the token and re-consents rather than failing.

`credentials.json` and `token.json` are gitignored and must stay that way.

### `cv_extractor.py` — extraction logic + GUI

- **`CVExtractor`** — takes any source + output dir, plus `on_progress` (log lines) and `on_fraction` (progress bar) callbacks, and a `strict` flag. Knows nothing about mbox, Gmail, or Tk. Per attachment it:
  1. Filters by extension/MIME type (`CV_EXTENSIONS` / `CV_MIME_TYPES`) and pins `safe_ext` — the extension that will actually be written — from whichever matched, via `MIME_TO_EXTENSION` if only the MIME type did. **Never taken from the sender's filename**, so a `resume.exe` sent with a forged `Content-Type: application/pdf` still lands as `.pdf`, not `.exe`.
  2. Applies the keyword heuristic (`_is_likely_cv`) against filename + subject using `CV_KEYWORDS`. `strict=False` short-circuits this to `True`.
  3. Fetches the payload — the first expensive step.
  4. Dedupes by SHA-256 of the payload (`seen_hashes`), so the same attachment forwarded across threads is saved once. Note this is per-instance: re-running does re-download.
  5. Writes `{sender}_{stem}{safe_ext}`, resolving collisions via `_unique_path` (`name_1.pdf`, `name_2.pdf`).
  6. Dumps metadata to `extraction_history.json` in the output folder.

  Note: `CONTENT_KEYWORDS` is defined but unused — content-based scoring isn't wired up, only filename/subject matching.

- **`App`** — a `customtkinter` window. A segmented button swaps between the mbox and Gmail source panels (`pack_forget()` / `pack(before=...)`). Extraction and OAuth each run on a background `threading.Thread` so the Tk mainloop stays responsive.

  **Tk is thread-affine.** Every widget mutation from a worker thread goes through `App._on_ui(fn)` → `self.after(0, fn)`. Do not call `.configure()`/`.set()` on a widget directly from a background thread.

  Python gotcha in this file: `except X as exc` unbinds `exc` when the block exits, so worker threads bind `detail = str(exc)` before handing it to a deferred lambda.
