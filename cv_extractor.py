"""
CV Extractor — Extract resume/CV attachments from a Google Takeout .mbox file.
GUI built with customtkinter. No API keys or OAuth required.
"""

import mailbox
import os
import email
import hashlib
import threading
import json
from pathlib import Path
from datetime import datetime

try:
    import customtkinter as ctk
    from tkinter import filedialog, messagebox
except ImportError:
    raise SystemExit(
        "Missing dependency: pip install customtkinter\n"
        "See requirements.txt for the full list."
    )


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


# ---------------------------------------------------------------------------
# Core extraction logic
# ---------------------------------------------------------------------------

class CVExtractor:
    """Parses an .mbox file and extracts CV/resume attachments."""

    def __init__(self, mbox_path: str, output_dir: str, on_progress=None):
        self.mbox_path = mbox_path
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.on_progress = on_progress  # callback(msg: str)
        self.seen_hashes: set[str] = set()
        self.results: list[dict] = []

    # -- public ------------------------------------------------------------

    def run(self):
        """Iterate the mbox and extract CV attachments. Returns result list."""
        mbox = mailbox.mbox(self.mbox_path)
        total = len(mbox)
        self._log(f"Opened mbox with {total} messages")

        for idx, message in enumerate(mbox, 1):
            if idx % 200 == 0 or idx == total:
                self._log(f"Scanning message {idx}/{total}…")
            self._process_message(message)

        self._save_history()
        self._log(f"Done — extracted {len(self.results)} CV(s)")
        return self.results

    # -- internals ---------------------------------------------------------

    def _process_message(self, message: email.message.Message):
        subject = str(message.get("Subject", ""))
        sender = str(message.get("From", ""))
        date_str = str(message.get("Date", ""))

        for part in message.walk():
            content_type = part.get_content_type()
            filename = part.get_filename()
            if not filename:
                continue

            ext = Path(filename).suffix.lower()
            if ext not in CV_EXTENSIONS and content_type not in CV_MIME_TYPES:
                continue

            # Score how likely this is a CV
            if not self._is_likely_cv(filename, subject):
                continue

            payload = part.get_payload(decode=True)
            if not payload:
                continue

            # Dedup by content hash
            file_hash = hashlib.sha256(payload).hexdigest()
            if file_hash in self.seen_hashes:
                continue
            self.seen_hashes.add(file_hash)

            # Build a descriptive filename: sender_originalname
            safe_sender = self._safe_name(sender.split("<")[0].strip())
            safe_filename = self._safe_name(filename)
            out_name = f"{safe_sender}_{safe_filename}" if safe_sender else safe_filename
            out_path = self.output_dir / out_name
            out_path.write_bytes(payload)

            record = {
                "filename": out_name,
                "original_filename": filename,
                "sender": sender,
                "subject": subject,
                "date": date_str,
                "hash": file_hash,
                "size_kb": round(len(payload) / 1024, 1),
            }
            self.results.append(record)
            self._log(f"  ✓ {out_name} ({record['size_kb']} KB)")

    def _is_likely_cv(self, filename: str, subject: str) -> bool:
        """Heuristic: does the filename or subject suggest this is a CV?"""
        text = f"{filename} {subject}".lower()
        return any(kw in text for kw in CV_KEYWORDS)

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


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("CV Extractor — Google Takeout")
        self.geometry("720x560")
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self._build_ui()

    def _build_ui(self):
        # -- mbox file picker -----------------------------------------------
        row_mbox = ctk.CTkFrame(self)
        row_mbox.pack(fill="x", padx=16, pady=(16, 4))

        ctk.CTkLabel(row_mbox, text="MBOX File:").pack(side="left", padx=(0, 8))
        self.mbox_var = ctk.StringVar()
        ctk.CTkEntry(row_mbox, textvariable=self.mbox_var, width=460).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(row_mbox, text="Browse", width=80, command=self._browse_mbox).pack(side="left", padx=(8, 0))

        # -- output folder picker -------------------------------------------
        row_out = ctk.CTkFrame(self)
        row_out.pack(fill="x", padx=16, pady=4)

        ctk.CTkLabel(row_out, text="Output Folder:").pack(side="left", padx=(0, 8))
        self.out_var = ctk.StringVar(value=str(Path.home() / "CVs_Extracted"))
        ctk.CTkEntry(row_out, textvariable=self.out_var, width=460).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(row_out, text="Browse", width=80, command=self._browse_output).pack(side="left", padx=(8, 0))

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

    # -- callbacks ----------------------------------------------------------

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

    def _start_extraction(self):
        mbox_path = self.mbox_var.get().strip()
        output_dir = self.out_var.get().strip()

        if not mbox_path or not os.path.isfile(mbox_path):
            messagebox.showerror("Error", "Please select a valid .mbox file.")
            return

        self.btn_extract.configure(state="disabled", text="Extracting…")
        self.log_box.delete("1.0", "end")
        self.progress.set(0)

        def run():
            try:
                extractor = CVExtractor(
                    mbox_path, output_dir, on_progress=self._append_log
                )
                # If strict mode is off, accept all attachments with CV extensions
                if not self.strict_var.get():
                    extractor._is_likely_cv = lambda fn, subj: True

                results = extractor.run()
                self._append_log(f"\n{'='*50}")
                self._append_log(f"Total CVs extracted: {len(results)}")
                self._append_log(f"Saved to: {output_dir}")
                self._append_log(f"Metadata saved to: {HISTORY_FILE}")
                self.progress.set(1)
            except Exception as e:
                self._append_log(f"\n✗ ERROR: {e}")
            finally:
                self.btn_extract.configure(state="normal", text="Extract CVs")

        threading.Thread(target=run, daemon=True).start()

    def _append_log(self, msg: str):
        """Thread-safe log append."""
        def _update():
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
        self.after(0, _update)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app = App()
    app.mainloop()
