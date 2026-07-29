"""
CV Extractor — Extract resume/CV attachments from Gmail or a Google Takeout .mbox.

Two modes:
  Local .mbox — offline, no setup, reads a Takeout export from disk.
  Gmail       — live, over the official Gmail API (OAuth). See README_GMAIL_SETUP.md.

GUI built with customtkinter.
"""

import hashlib
import json
import os
import threading
from pathlib import Path

try:
    import customtkinter as ctk
    from tkinter import filedialog, messagebox
except ImportError:
    raise SystemExit(
        "Missing dependency: pip install customtkinter\n"
        "See requirements.txt for the full list."
    )

import gmail_auth
from sources import DEFAULT_QUERY, GmailSource, MboxSource


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CV_EXTENSIONS = {".pdf", ".doc", ".docx"}

# MIME types that match CV file formats
CV_MIME_TYPES = {
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

# The extension we write when we accept an attachment on its MIME type alone.
# Keys must stay in sync with CV_MIME_TYPES.
MIME_TO_EXTENSION = {
    "application/pdf": ".pdf",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}

# Keywords that suggest an attachment is a CV/resume (checked against filename + email subject)
CV_KEYWORDS = [
    "cv", "resume", "curriculum", "vitae", "application",
    "applicant", "hire", "candidate", "portfolio",
]

# Keywords in the file content that strongly suggest it's a CV
CONTENT_KEYWORDS = [
    "experience", "education", "skills", "employment",
    "objective", "summary", "references", "qualification",
    "work history", "certifications", "proficiency",
]

HISTORY_FILE = "extraction_history.json"

MODE_MBOX = "Local .mbox"
MODE_GMAIL = "Gmail"


# ---------------------------------------------------------------------------
# Core extraction logic
# ---------------------------------------------------------------------------

class CVExtractor:
    """Extracts CV/resume attachments from any MessageSource.

    Knows nothing about where messages come from (mbox vs Gmail) or about the
    GUI — progress is reported through callbacks.
    """

    def __init__(self, source, output_dir: str, on_progress=None,
                 on_fraction=None, strict: bool = True):
        self.source = source
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.on_progress = on_progress    # callback(msg: str)
        self.on_fraction = on_fraction    # callback(value: float 0..1)
        self.strict = strict
        self.seen_hashes: set[str] = set()
        self.results: list[dict] = []

    # -- public ------------------------------------------------------------

    def run(self):
        """Iterate the source and extract CV attachments. Returns result list."""
        total = self.source.count()
        if total:
            self._log(f"Found {total} message(s) to scan")
        else:
            self._log("Scanning messages…")

        # Aim for roughly 50 progress lines regardless of mailbox size.
        log_every = max(1, min(200, (total or 10_000) // 50))

        idx = 0
        try:
            for idx, message in enumerate(self.source.messages(), 1):
                if idx % log_every == 0 or idx == total:
                    self._log(f"Scanning message {idx}/{total or '?'}…")
                    if total:
                        self._fraction(idx / total)
                self._process(message)
        finally:
            # Sources may hold resources (MboxSource keeps a file handle open).
            close = getattr(self.source, "close", None)
            if close:
                close()

        self._save_history()
        self._fraction(1.0)
        self._log(f"Done — scanned {idx} message(s), extracted {len(self.results)} CV(s)")
        return self.results

    # -- internals ---------------------------------------------------------

    def _process(self, message):
        for attachment in message.attachments:
            # A sender controls BOTH the filename and the declared MIME type, so
            # accepting on either alone would let "resume.exe" through on the
            # strength of a forged "Content-Type: application/pdf". Decide the
            # extension we will actually write, and never trust the sender's.
            ext = Path(attachment.filename).suffix.lower()
            if ext in CV_EXTENSIONS:
                safe_ext = ext
            elif attachment.content_type in CV_MIME_TYPES:
                safe_ext = MIME_TO_EXTENSION[attachment.content_type]
            else:
                continue

            # Score how likely this is a CV
            if not self._is_likely_cv(attachment.filename, message.subject):
                continue

            # Only now do we pay for the bytes — under Gmail this is a network
            # round-trip, so every filter above it is a saved request.
            payload = attachment.fetch()
            if not payload:
                continue

            # Dedup by content hash
            file_hash = hashlib.sha256(payload).hexdigest()
            if file_hash in self.seen_hashes:
                continue
            self.seen_hashes.add(file_hash)

            # Build a descriptive filename: sender_originalname. The extension is
            # forced to safe_ext, so a hostile attachment can never land on disk
            # as .exe/.bat/.lnk however it was named or typed.
            safe_sender = self._safe_name(message.sender.split("<")[0].strip())
            safe_stem = self._safe_name(Path(attachment.filename).stem)
            safe_filename = f"{safe_stem or 'attachment'}{safe_ext}"
            out_name = f"{safe_sender}_{safe_filename}" if safe_sender else safe_filename
            out_path = self._unique_path(out_name)
            out_path.write_bytes(payload)

            record = {
                "filename": out_path.name,
                "original_filename": attachment.filename,
                "sender": message.sender,
                "subject": message.subject,
                "date": message.date,
                "hash": file_hash,
                "size_kb": round(len(payload) / 1024, 1),
            }
            self.results.append(record)
            self._log(f"  ✓ {out_path.name} ({record['size_kb']} KB)")

    def _is_likely_cv(self, filename: str, subject: str) -> bool:
        """Heuristic: does the filename or subject suggest this is a CV?

        With strict mode off, every attachment with a CV extension is accepted.
        """
        if not self.strict:
            return True
        text = f"{filename} {subject}".lower()
        return any(kw in text for kw in CV_KEYWORDS)

    def _unique_path(self, name: str) -> Path:
        """Resolve filename collisions with a numeric suffix: name_1.pdf, name_2.pdf…

        Two candidates both attaching 'resume.pdf' must not overwrite each other.
        """
        candidate = self.output_dir / name
        if not candidate.exists():
            return candidate
        stem, suffix = Path(name).stem, Path(name).suffix
        counter = 1
        while True:
            candidate = self.output_dir / f"{stem}_{counter}{suffix}"
            if not candidate.exists():
                return candidate
            counter += 1

    @staticmethod
    def _safe_name(name: str) -> str:
        """Strip characters that are invalid in filenames."""
        return "".join(c if c.isalnum() or c in ".-_ " else "" for c in name).strip()[:80]

    def _save_history(self):
        history_path = self.output_dir / HISTORY_FILE
        with open(history_path, "w", encoding="utf-8") as f:
            json.dump(self.results, f, indent=2, ensure_ascii=False)

    def _log(self, msg: str):
        if self.on_progress:
            self.on_progress(msg)

    def _fraction(self, value: float):
        if self.on_fraction:
            self.on_fraction(value)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("CV Extractor — Gmail / Google Takeout")
        self.geometry("820x680")
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.gmail_service = None
        self.gmail_email = None

        self._build_ui()

    def _build_ui(self):
        # -- source mode selector -------------------------------------------
        row_mode = ctk.CTkFrame(self)
        row_mode.pack(fill="x", padx=16, pady=(16, 4))

        ctk.CTkLabel(row_mode, text="Source:").pack(side="left", padx=(0, 8))
        self.mode_var = ctk.StringVar(value=MODE_MBOX)
        ctk.CTkSegmentedButton(row_mode, values=[MODE_MBOX, MODE_GMAIL],
                               variable=self.mode_var,
                               command=self._on_mode_change).pack(side="left")

        # -- mbox source panel ----------------------------------------------
        self.frame_mbox = ctk.CTkFrame(self)

        ctk.CTkLabel(self.frame_mbox, text="MBOX File:").pack(side="left", padx=(0, 8))
        self.mbox_var = ctk.StringVar()
        ctk.CTkEntry(self.frame_mbox, textvariable=self.mbox_var, width=460).pack(
            side="left", fill="x", expand=True)
        ctk.CTkButton(self.frame_mbox, text="Browse", width=80,
                      command=self._browse_mbox).pack(side="left", padx=(8, 0))

        # -- gmail source panel ----------------------------------------------
        self.frame_gmail = ctk.CTkFrame(self)

        row_auth = ctk.CTkFrame(self.frame_gmail, fg_color="transparent")
        row_auth.pack(fill="x", pady=(0, 6))
        self.btn_connect = ctk.CTkButton(row_auth, text="Connect to Gmail", width=150,
                                         command=self._connect_gmail)
        self.btn_connect.pack(side="left")
        ctk.CTkButton(row_auth, text="Disconnect", width=100, fg_color="gray30",
                      command=self._disconnect_gmail).pack(side="left", padx=(8, 0))
        self.lbl_gmail_status = ctk.CTkLabel(row_auth, text="Not connected",
                                             text_color="gray70")
        self.lbl_gmail_status.pack(side="left", padx=(12, 0))

        row_query = ctk.CTkFrame(self.frame_gmail, fg_color="transparent")
        row_query.pack(fill="x")
        ctk.CTkLabel(row_query, text="Search:").pack(side="left", padx=(0, 8))
        self.query_var = ctk.StringVar(value=DEFAULT_QUERY)
        ctk.CTkEntry(row_query, textvariable=self.query_var).pack(
            side="left", fill="x", expand=True)

        ctk.CTkLabel(
            self.frame_gmail,
            text="Gmail search syntax — try adding  newer_than:1y  or  label:Recruitment",
            text_color="gray60", font=ctk.CTkFont(size=11),
        ).pack(anchor="w", pady=(4, 0))

        # -- output folder picker -------------------------------------------
        self.row_out = ctk.CTkFrame(self)
        self.row_out.pack(fill="x", padx=16, pady=4)

        ctk.CTkLabel(self.row_out, text="Output Folder:").pack(side="left", padx=(0, 8))
        self.out_var = ctk.StringVar(value=str(Path.home() / "CVs_Extracted"))
        ctk.CTkEntry(self.row_out, textvariable=self.out_var, width=460).pack(
            side="left", fill="x", expand=True)
        ctk.CTkButton(self.row_out, text="Browse", width=80,
                      command=self._browse_output).pack(side="left", padx=(8, 0))

        # -- options --------------------------------------------------------
        row_opts = ctk.CTkFrame(self)
        row_opts.pack(fill="x", padx=16, pady=4)

        self.strict_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(row_opts, text="Strict mode (only extract if filename/subject contains CV keywords)",
                        variable=self.strict_var).pack(side="left")

        # -- extract button -------------------------------------------------
        self.btn_extract = ctk.CTkButton(self, text="Extract CVs", height=40,
                                         font=ctk.CTkFont(size=14, weight="bold"),
                                         command=self._start_extraction)
        self.btn_extract.pack(padx=16, pady=12)

        # -- progress bar ---------------------------------------------------
        self.progress = ctk.CTkProgressBar(self)
        self.progress.pack(fill="x", padx=16, pady=(0, 4))
        self.progress.set(0)

        # -- log area -------------------------------------------------------
        self.log_box = ctk.CTkTextbox(self, height=260, state="normal")
        self.log_box.pack(fill="both", expand=True, padx=16, pady=(4, 16))

        self._on_mode_change(self.mode_var.get())

    # -- source mode --------------------------------------------------------

    def _on_mode_change(self, mode: str):
        """Swap the source panel. `before=` keeps it above the output row."""
        self.frame_mbox.pack_forget()
        self.frame_gmail.pack_forget()
        panel = self.frame_gmail if mode == MODE_GMAIL else self.frame_mbox
        panel.pack(fill="x", padx=16, pady=4, before=self.row_out)

        if mode == MODE_GMAIL and gmail_auth.is_connected() and not self.gmail_service:
            self._set_gmail_status("Cached token found — click Connect", "gray70")

    # -- gmail auth ---------------------------------------------------------

    def _connect_gmail(self):
        self.btn_connect.configure(state="disabled", text="Connecting…")
        self._set_gmail_status("Waiting for browser consent…", "gray70")

        def work():
            try:
                creds = gmail_auth.get_credentials()
                service = gmail_auth.build_service(creds)
                address = gmail_auth.get_email_address(service)
            except Exception as exc:
                # Bind now: `exc` is unbound once the except block exits, so a
                # lambda that reads it later would raise NameError.
                detail = str(exc)
                self._append_log(f"\n✗ Gmail auth failed:\n{detail}")
                self._on_ui(lambda: self._set_gmail_status("Not connected", "#e06c75"))
            else:
                self.gmail_service = service
                self.gmail_email = address
                self._append_log(f"Connected to Gmail as {address}")
                self._on_ui(lambda: self._set_gmail_status(f"Connected as {address}", "#98c379"))
            finally:
                self._on_ui(lambda: self.btn_connect.configure(
                    state="normal", text="Connect to Gmail"))

        threading.Thread(target=work, daemon=True).start()

    def _disconnect_gmail(self):
        self.gmail_service = None
        self.gmail_email = None
        had_token = gmail_auth.disconnect()
        self._set_gmail_status("Not connected", "gray70")
        self._append_log("Disconnected from Gmail"
                         + ("" if had_token else " (no cached token)"))

    def _set_gmail_status(self, text: str, colour: str = "gray70"):
        self.lbl_gmail_status.configure(text=text, text_color=colour)

    # -- file pickers -------------------------------------------------------

    def _browse_mbox(self):
        path = filedialog.askopenfilename(
            filetypes=[("MBOX files", "*.mbox"), ("All files", "*.*")]
        )
        if path:
            self.mbox_var.set(path)

    def _browse_output(self):
        current = Path(self.out_var.get().strip() or Path.home())
        initialdir = current if current.is_dir() else current.parent
        if not initialdir.is_dir():
            initialdir = Path.home()
        # Use a file-open dialog (shows file listings) instead of the native
        # folder-browser (which never lists files, even for context) — the
        # chosen file's parent folder becomes the output directory.
        path = filedialog.askopenfilename(
            initialdir=str(initialdir),
            title="Select any file inside the desired output folder",
        )
        if path:
            self.out_var.set(str(Path(path).parent))

    # -- extraction ---------------------------------------------------------

    def _start_extraction(self):
        mode = self.mode_var.get()
        output_dir = self.out_var.get().strip()

        if not output_dir:
            messagebox.showerror("Error", "Please choose an output folder.")
            return

        # Building a source is cheap and does no I/O, so it's safe on the UI thread.
        if mode == MODE_GMAIL:
            if not self.gmail_service:
                messagebox.showerror("Error", "Connect to Gmail first.")
                return
            query = self.query_var.get().strip() or DEFAULT_QUERY
            source = GmailSource(self.gmail_service, query)
            banner = f"Searching Gmail ({self.gmail_email}) for: {query}"
        else:
            mbox_path = self.mbox_var.get().strip()
            if not mbox_path or not os.path.isfile(mbox_path):
                messagebox.showerror("Error", "Please select a valid .mbox file.")
                return
            source = MboxSource(mbox_path)
            banner = f"Reading {mbox_path}"

        self.btn_extract.configure(state="disabled", text="Extracting…")
        self.log_box.delete("1.0", "end")
        self.progress.set(0)
        self._append_log(banner)

        strict = self.strict_var.get()

        def run():
            try:
                extractor = CVExtractor(
                    source, output_dir,
                    on_progress=self._append_log,
                    on_fraction=self._set_progress,
                    strict=strict,
                )
                results = extractor.run()
                self._append_log(f"\n{'='*50}")
                self._append_log(f"Total CVs extracted: {len(results)}")
                self._append_log(f"Saved to: {output_dir}")
                self._append_log(f"Metadata saved to: {HISTORY_FILE}")
            except Exception as exc:
                self._append_log(f"\n✗ ERROR: {exc}")
            finally:
                # Widget calls must go back to the UI thread — this runs on the worker.
                self._on_ui(lambda: self.btn_extract.configure(
                    state="normal", text="Extract CVs"))

        threading.Thread(target=run, daemon=True).start()

    # -- UI thread marshalling ----------------------------------------------

    def _on_ui(self, fn):
        """Queue `fn` onto the Tk event loop — Tk's Control.Invoke / Dispatcher."""
        self.after(0, fn)

    def _append_log(self, msg: str):
        """Thread-safe log append."""
        def _update():
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
        self._on_ui(_update)

    def _set_progress(self, value: float):
        """Thread-safe progress update."""
        self._on_ui(lambda: self.progress.set(value))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app = App()
    app.mainloop()
