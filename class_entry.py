# class_entry.py
# Standalone tool: enter classes from a CSV into ASAP (student information system).
#
# How it works
#   1. Pick a CSV with one class per row.
#   2. Click "Open browser" and log into ASAP yourself, then go to the page
#      where you add a class.
#   3. Click "Start entry". For each row the tool clicks the Add button, fills
#      each form field, and clicks Save. Rows that fail are logged and written
#      to a *_failed.csv so you can fix and re-run just those.
#
# Setup (one time):
#   py -m pip install playwright
#   py -m playwright install chromium
#
# Run:
#   py class_entry.py
#
# class_entry_config.json (created next to this file on first run) maps CSV
# columns to the field labels shown on the ASAP form. Edit it to match ASAP.

import csv
import json
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "class_entry_config.json")

DEFAULT_CONFIG = {
    "start_url": "",
    "add_button_text": "Add",
    "save_button_text": "Save",
    # CSV column name -> label of the field on the ASAP form
    "fields": {
        "course_name": "Course Name",
        "section": "Section",
        "teacher": "Teacher",
        "period": "Period",
        "room": "Room",
    },
    "timeout_ms": 8000,
}


def load_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    return {**DEFAULT_CONFIG, **cfg}


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def fill_field(page, label, value, timeout):
    """Fill a text box or pick from a dropdown, found by its visible label."""
    loc = page.get_by_label(label, exact=False).first
    loc.wait_for(timeout=timeout)
    tag = loc.evaluate("e => e.tagName.toLowerCase()")
    if tag == "select":
        loc.select_option(label=value)
    else:
        loc.fill(value)


def enter_row(page, row, cfg):
    timeout = cfg["timeout_ms"]
    page.get_by_role("button", name=cfg["add_button_text"]).first.click(timeout=timeout)
    for column, label in cfg["fields"].items():
        value = (row.get(column) or "").strip()
        if value:
            fill_field(page, label, value, timeout)
    page.get_by_role("button", name=cfg["save_button_text"]).first.click(timeout=timeout)
    page.wait_for_load_state("networkidle", timeout=timeout)


class Worker(threading.Thread):
    """Owns the Playwright browser; Playwright must stay on one thread."""

    def __init__(self, cfg, log, cmds):
        super().__init__(daemon=True)
        self.cfg, self.log, self.cmds = cfg, log, cmds

    def run(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False)
            page = browser.new_page()
            if self.cfg["start_url"]:
                page.goto(self.cfg["start_url"])
            self.log("Browser open. Log into ASAP and go to the add-class page.")
            while True:
                cmd = self.cmds.get()
                if cmd[0] == "quit":
                    break
                if cmd[0] == "run":
                    self.run_batch(page, cmd[1], cmd[2], cmd[3])
            browser.close()

    def run_batch(self, page, rows, dry_run, csv_path):
        failed = []
        for i, row in enumerate(rows, 1):
            name = row.get("course_name") or f"row {i}"
            if dry_run:
                self.log(f"[dry run] {i}/{len(rows)}: {name} -> {row}")
                continue
            try:
                enter_row(page, row, self.cfg)
                self.log(f"OK   {i}/{len(rows)}: {name}")
            except Exception as e:
                self.log(f"FAIL {i}/{len(rows)}: {name} ({str(e).splitlines()[0]})")
                failed.append(row)
                try:
                    page.reload()
                except Exception:
                    pass
        if failed:
            out = os.path.splitext(csv_path)[0] + "_failed.csv"
            with open(out, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(failed)
            self.log(f"{len(failed)} failed. Saved to {out}")
        self.log("Done.")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ASAP Class Entry")
        self.geometry("640x460")
        self.cfg = load_config()
        self.cmds = queue.Queue()
        self.logq = queue.Queue()
        self.worker = None

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        self.path = tk.StringVar()
        ttk.Entry(top, textvariable=self.path).pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Choose CSV...", command=self.pick).pack(side="left", padx=4)

        bar = ttk.Frame(self, padding=(8, 0))
        bar.pack(fill="x")
        ttk.Button(bar, text="1. Open browser", command=self.open_browser).pack(side="left")
        ttk.Button(bar, text="2. Start entry", command=self.start).pack(side="left", padx=6)
        self.dry = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Dry run (don't click anything)", variable=self.dry).pack(side="left")

        self.out = scrolledtext.ScrolledText(self, state="disabled", height=20)
        self.out.pack(fill="both", expand=True, padx=8, pady=8)
        self.after(150, self.drain)
        self.protocol("WM_DELETE_WINDOW", self.close)

    def log(self, msg):
        self.logq.put(msg)

    def drain(self):
        while not self.logq.empty():
            self.out.config(state="normal")
            self.out.insert("end", self.logq.get() + "\n")
            self.out.see("end")
            self.out.config(state="disabled")
        self.after(150, self.drain)

    def pick(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.path.set(p)

    def open_browser(self):
        if self.worker and self.worker.is_alive():
            return
        self.worker = Worker(self.cfg, self.log, self.cmds)
        self.worker.start()

    def start(self):
        if not (self.worker and self.worker.is_alive()):
            return messagebox.showinfo("Open browser first", "Click 'Open browser' and log into ASAP first.")
        if not os.path.exists(self.path.get()):
            return messagebox.showinfo("No CSV", "Choose a CSV file first.")
        rows = read_rows(self.path.get())
        if not rows:
            return messagebox.showinfo("Empty CSV", "That file has no rows.")
        self.cmds.put(("run", rows, self.dry.get(), self.path.get()))

    def close(self):
        self.cmds.put(("quit",))
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
