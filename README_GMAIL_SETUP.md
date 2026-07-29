# Gmail setup (one-time, ~10 minutes)

The Gmail mode talks to the official Gmail API, which needs an OAuth client of
your own. None of this can be automated — it all happens in a browser. The local
`.mbox` mode needs none of it.

## 1. Create the OAuth client

1. Go to <https://console.cloud.google.com> and create a project (e.g. `cv-extractor`).
2. **APIs & Services → Library** → search **Gmail API** → **Enable**.
3. **Google Auth Platform → Branding** — set the app name, your user support
   email, and your contact email. Accept the user data policy.
4. **Google Auth Platform → Audience** — choose **External**.
   ("Internal" only exists for Google Workspace organisations; a personal
   `@gmail.com` account must use External.)
   Then under **Test users**, **add your own Gmail address**. Skip this and the
   consent screen will refuse you.
5. **Google Auth Platform → Data Access** — add the scope
   `https://www.googleapis.com/auth/gmail.readonly`. It will be flagged as
   *restricted*; that's expected.
6. **Google Auth Platform → Clients → Create client → Application type: Desktop app.**
   Download the JSON and save it beside `cv_extractor.py` as **`credentials.json`**.

## 2. Install and connect

```powershell
pip install -r requirements.txt
python gmail_auth.py          # smoke-test auth on its own before using the GUI
```

Your browser opens. You will see **"Google hasn't verified this app"** —
click **Advanced → Go to \<app name\> (unsafe)**. This is normal for an
unverified personal app; it's your own client reading your own mailbox.

On success it prints `OK — connected as you@gmail.com` and writes `token.json`.

Then run the app, pick **Gmail** as the source, and click **Connect to Gmail**.

## 3. Things that will happen

**You'll have to re-consent about once a week.** `gmail.readonly` is a Google
*restricted* scope, so the app stays in "Testing" mode, and Google caps
Testing-mode refresh tokens at **7 days**. When it expires the app quietly
discards the stale token and re-opens the browser. Removing this limit requires
full Google OAuth verification plus a CASA Tier 2 security assessment — not
worth it for a personal tool.

**Quota.** 6,000 units per minute per user. `messages.list` costs 5 units,
`messages.get` and `attachments.get` cost 20 each — roughly 300 messages/minute.
A targeted search keeps a run to tens of messages, so you're unlikely to notice;
if you do hit it, the client backs off and retries automatically.

## 4. Search syntax

The **Search** box takes standard Gmail query operators. Default:

```
has:attachment (filename:pdf OR filename:doc OR filename:docx) (cv OR resume OR curriculum OR vitae)
```

Useful additions:

| Operator | Effect |
| --- | --- |
| `newer_than:1y` | last year only (`d`/`m`/`y`) |
| `label:Recruitment` | one label |
| `from:@agency.com` | one sender domain |
| `after:2026/01/01` | absolute date bound |
| `-in:spam` | exclude spam |

Narrower queries are faster and cheaper — the filtering happens on Google's side
before anything is downloaded.

## 5. Security

`credentials.json` (your client secret) and `token.json` (a live read grant on
your mailbox) are both gitignored. Never commit either. **Disconnect** in the app
deletes `token.json`; to fully revoke, remove the app at
<https://myaccount.google.com/permissions>.
