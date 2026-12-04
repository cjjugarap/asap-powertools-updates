# class_entry.py
# Standalone tool: enter classes from a CSV into ASAP (student information system).
#
# How it works
#   1. Pick a CSV with one class per row.
#   2. Click "Open browser", log into ASAP yourself, then go to the page where
#      you add a class. (Or set "add_class_url" in the config and the tool will
#      load that page for every row.)
#   3. Click "Start entry". For each row the tool clicks the Add button, fills
#      each form field, and clicks Save. Rows that fail are logged and written
#      to a *_failed.csv so you can fix and re-run just those.
#
# Setup (one time):
#   py -m pip install selenium
#
# Run:
#   py class_entry.py
#
# class_entry_config.json (created next to this file on first run) tells the
# tool which CSV column goes into which ASAP form field. Edit it to match ASAP.
# The click/type/dropdown helpers are borrowed from the existing ASAP bot.

import csv
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "class_entry_config.json")

HOME_URL = "https://app.asapconnected.com/default.aspx"

DEFAULT_CONFIG = {
    "home_url": HOME_URL,
    # If set, this page is loaded before every row instead of clicking Add.
    "add_class_url": "",
    "add_button_text": "Add",
    "save_button_text": "Save",
    # One entry per form field. "column" is the CSV header, "label" is the text
    # shown next to the field in ASAP. "type" is auto, text, select or radcombo.
    # Optional "id" skips the label lookup and finds the field by its HTML id.
    "fields": [
        {"column": "course_name", "label": "Course Name", "type": "auto"},
        {"column": "section", "label": "Section", "type": "auto"},
        {"column": "teacher", "label": "Teacher", "type": "auto"},
        {"column": "period", "label": "Period", "type": "auto"},
        {"column": "room", "label": "Room", "type": "auto"},
    ],
    "timeout_seconds": 15,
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


def normalize_text(s):
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def xpath_literal(s):
    """Quote a string for use inside an XPath expression."""
    if "'" not in s:
        return f"'{s}'"
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in s.split("'")) + ")"


class Bot:
    """Selenium helpers (adapted from the existing ASAP bot)."""

    def __init__(self, driver, timeout, log):
        self.driver = driver
        self.wait = WebDriverWait(driver, timeout)
        self.log = log

    def inner_text(self, el):
        try:
            return self.driver.execute_script(
                "return arguments[0].innerText || arguments[0].textContent || '';", el) or ""
        except Exception:
            return el.text or ""

    def safe_click(self, el, label="element", retries=3):
        last = None
        for attempt in range(1, retries + 1):
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                time.sleep(0.05)
                try:
                    el.click()
                except (ElementClickInterceptedException, StaleElementReferenceException):
                    self.driver.execute_script("arguments[0].click();", el)
                return
            except (StaleElementReferenceException, ElementClickInterceptedException) as e:
                last = e
                self.log(f"  retry {attempt}/{retries} clicking {label}")
                time.sleep(0.25)
        if last:
            raise last

    def safe_send_keys(self, el, text, label="input", retries=3):
        last = None
        for attempt in range(1, retries + 1):
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                time.sleep(0.05)
                el.click()
                try:
                    el.clear()
                except Exception:
                    el.send_keys(Keys.CONTROL, "a")
                    el.send_keys(Keys.BACKSPACE)
                el.send_keys(text)
                return
            except (StaleElementReferenceException, ElementClickInterceptedException) as e:
                last = e
                self.log(f"  retry {attempt}/{retries} typing in {label}")
                time.sleep(0.25)
        if last:
            raise last

    def select_radcombo_value(self, input_el, target_text):
        """Pick an item in ASAP's Telerik combo box. Returns True on success."""
        target = normalize_text(target_text)
        if normalize_text(input_el.get_attribute("value")) == target:
            return True
        input_id = input_el.get_attribute("id") or ""
        dropdown_id = input_id.replace("_Input", "_DropDown")
        self.safe_click(input_el, "combo box")
        dropdown = self.wait.until(EC.presence_of_element_located((By.ID, dropdown_id)))
        self.wait.until(lambda d: dropdown.is_displayed())
        self.wait.until(lambda d: any(
            self.inner_text(i).strip() for i in dropdown.find_elements(By.CSS_SELECTOR, "li.rcbItem")))
        items = [(i, normalize_text(self.inner_text(i)))
                 for i in dropdown.find_elements(By.CSS_SELECTOR, "li.rcbItem")]
        match = next((i for i, t in items if t == target), None) \
            or next((i for i, t in items if t and target in t), None)
        if not match:
            self.log("  options available: " + ", ".join(t for _, t in items if t))
            return False
        self.driver.execute_script("arguments[0].click();", match)
        try:
            self.wait.until(lambda d: normalize_text(
                d.find_element(By.ID, input_id).get_attribute("value")) == target)
            return True
        except TimeoutException:
            return False

    def find_button(self, text):
        t = xpath_literal(text)
        xp = (f"//input[(@type='submit' or @type='button') and contains(@value, {t})]"
              f" | //button[contains(normalize-space(.), {t})]"
              f" | //a[contains(normalize-space(.), {t})]")
        return self.wait.until(EC.element_to_be_clickable((By.XPATH, xp)))

    def find_field(self, spec):
        if spec.get("id"):
            return self.wait.until(EC.presence_of_element_located((By.ID, spec["id"])))
        t = xpath_literal(spec["label"])
        label = self.wait.until(EC.presence_of_element_located(
            (By.XPATH, f"//label[contains(normalize-space(.), {t})]")))
        target_id = label.get_attribute("for")
        if target_id:
            return self.driver.find_element(By.ID, target_id)
        # No "for" attribute: take the first input/select after the label.
        return label.find_element(By.XPATH, "following::*[self::input or self::select][1]")

    def fill_field(self, spec, value):
        el = self.find_field(spec)
        kind = spec.get("type", "auto")
        if kind == "auto":
            cls = el.get_attribute("class") or ""
            if el.tag_name.lower() == "select":
                kind = "select"
            elif "rcbInput" in cls or (el.get_attribute("id") or "").endswith("_Input"):
                kind = "radcombo"
            else:
                kind = "text"
        if kind == "select":
            Select(el).select_by_visible_text(value)
        elif kind == "radcombo":
            if not self.select_radcombo_value(el, value):
                raise RuntimeError(f"could not pick '{value}' for {spec['label']}")
        else:
            self.safe_send_keys(el, value, spec["label"])

    def enter_row(self, row, cfg):
        if cfg["add_class_url"]:
            self.driver.get(cfg["add_class_url"])
        else:
            self.safe_click(self.find_button(cfg["add_button_text"]), "Add button")
        for spec in cfg["fields"]:
            value = (row.get(spec["column"]) or "").strip()
            if value:
                self.fill_field(spec, value)
        self.safe_click(self.find_button(cfg["save_button_text"]), "Save button")
        time.sleep(1)


class Worker(threading.Thread):
    """Owns the browser; Selenium is driven from this one thread."""

    def __init__(self, cfg, log, cmds):
        super().__init__(daemon=True)
        self.cfg, self.log, self.cmds = cfg, log, cmds

    def run(self):
        opts = webdriver.ChromeOptions()
        opts.add_experimental_option("detach", True)
        driver = webdriver.Chrome(options=opts)
        bot = Bot(driver, self.cfg["timeout_seconds"], self.log)
        driver.get(self.cfg["home_url"])
        self.log("Browser open. Log into ASAP and go to the add-class page.")
        while True:
            cmd = self.cmds.get()
            if cmd[0] == "quit":
                break
            if cmd[0] == "run":
                self.run_batch(bot, *cmd[1:])
        try:
            driver.quit()
        except Exception:
            pass

    def run_batch(self, bot, rows, dry_run, csv_path):
        failed = []
        for i, row in enumerate(rows, 1):
            name = row.get("course_name") or f"row {i}"
            if dry_run:
                self.log(f"[dry run] {i}/{len(rows)}: {name} -> {row}")
                continue
            try:
                bot.enter_row(row, self.cfg)
                self.log(f"OK   {i}/{len(rows)}: {name}")
            except Exception as e:
                self.log(f"FAIL {i}/{len(rows)}: {name} ({str(e).splitlines()[0] if str(e) else type(e).__name__})")
                failed.append(row)
                try:
                    bot.driver.refresh()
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
