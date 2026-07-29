"""
Google OAuth 2.0 for the Gmail API (desktop "installed app" flow).

Two files matter here, both gitignored:
  credentials.json — the OAuth client secret you download from Google Cloud.
  token.json       — written by us after you consent; caches the grant so the
                     browser only opens once.

See README_GMAIL_SETUP.md for the one-time Google Cloud setup.
"""

import json
import os
from pathlib import Path

# The Google libraries are only needed for Gmail mode. Import them lazily-ish so
# that a user who only cares about local .mbox files can run the app without
# installing them. GOOGLE_LIBS_ERROR is surfaced in the UI if Gmail is selected.
try:
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    GOOGLE_LIBS_ERROR = None
except ImportError as exc:  # pragma: no cover - depends on local install
    GOOGLE_LIBS_ERROR = (
        f"Gmail support needs extra packages ({exc}).\n"
        "Run:  pip install -r requirements.txt"
    )


# Read-only access to Gmail. This is a Google "restricted" scope, which is why
# the app stays in Testing mode and the refresh token expires every 7 days.
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "token.json"

SETUP_HELP = (
    f"{CREDENTIALS_FILE} not found.\n\n"
    "One-time setup:\n"
    "  1. console.cloud.google.com -> create a project\n"
    "  2. APIs & Services -> Library -> enable 'Gmail API'\n"
    "  3. Google Auth Platform -> Branding -> fill in app name + emails\n"
    "  4. Audience -> External, and add your own address under 'Test users'\n"
    "  5. Data Access -> add scope https://www.googleapis.com/auth/gmail.readonly\n"
    "  6. Clients -> Create client -> 'Desktop app' -> download the JSON\n"
    f"  7. Save it as '{CREDENTIALS_FILE}' next to cv_extractor.py\n\n"
    "See README_GMAIL_SETUP.md for the full walkthrough."
)


class GmailAuthError(RuntimeError):
    """Raised with a human-readable message when authentication can't proceed."""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_credentials(credentials_path: str = CREDENTIALS_FILE,
                    token_path: str = TOKEN_FILE):
    """Return valid Gmail credentials, running the consent flow if needed.

    Blocks on a browser window the first time (and roughly weekly after that,
    once Google expires the Testing-mode refresh token), so never call this on
    the UI thread.
    """
    if GOOGLE_LIBS_ERROR:
        raise GmailAuthError(GOOGLE_LIBS_ERROR)

    token_file = Path(token_path)
    creds = None

    # 1. Try the cached grant from a previous run.
    if token_file.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
        except (ValueError, json.JSONDecodeError):
            # Corrupt or hand-edited token file — throw it away and re-consent.
            creds = None

    # 2. Refresh it if it has merely gone stale.
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            # This is the 7-day Testing-mode expiry (or a revoked grant). It is
            # expected, not exceptional — drop the token and fall through to a
            # fresh consent below rather than failing the run.
            creds = None
            token_file.unlink(missing_ok=True)

    # 3. No usable credentials: run the full browser consent flow.
    if not creds or not creds.valid:
        if not Path(credentials_path).is_file():
            raise GmailAuthError(SETUP_HELP)
        flow = InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)
        # port=0 picks a free localhost port for the one-shot redirect receiver.
        creds = flow.run_local_server(port=0)

        # 4. Cache it. 0o600 keeps it out of reach of other users on the box;
        #    on Windows this is a no-op but harmless.
        token_file.write_text(creds.to_json(), encoding="utf-8")
        try:
            os.chmod(token_file, 0o600)
        except OSError:
            pass

    return creds


def build_service(creds):
    """Build the Gmail API client from credentials."""
    if GOOGLE_LIBS_ERROR:
        raise GmailAuthError(GOOGLE_LIBS_ERROR)
    # cache_discovery=False silences a noisy warning from oauth2client's absence.
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def get_email_address(service) -> str:
    """Return the address of the authenticated mailbox (for the UI status line)."""
    profile = service.users().getProfile(userId="me").execute()
    return profile.get("emailAddress", "unknown")


def disconnect(token_path: str = TOKEN_FILE) -> bool:
    """Delete the cached token. Returns True if there was one to delete."""
    token_file = Path(token_path)
    existed = token_file.exists()
    token_file.unlink(missing_ok=True)
    return existed


def is_connected(token_path: str = TOKEN_FILE) -> bool:
    """Cheap check for a cached token, without touching the network."""
    return Path(token_path).exists()


if __name__ == "__main__":
    # Smoke test:  python gmail_auth.py
    try:
        credentials = get_credentials()
        gmail = build_service(credentials)
        print(f"OK — connected as {get_email_address(gmail)}")
    except GmailAuthError as err:
        raise SystemExit(f"\n{err}\n")
