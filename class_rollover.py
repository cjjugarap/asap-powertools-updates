# class_rollover.py
# Standalone tool: roll classes over in ASAP by copying them into a new time period.
#
# What it automates (the same steps you do by hand):
#   1. On https://admin.asapconnected.com/classes, click Filters and pick the
#      time period you want to work from. That gives a list of classes.
#   2. For each class: select it, click the ellipsis (3 dots) button, choose
#      "Copy this class", then fill in the Copy class dialog (time period,
#      start date, end date, optional class code, "Copy Existing Enrollments")
#      and click "Copy class".
#
# How to use it:
#   1. Click "1. Open browser", log into ASAP, and leave it on the Classes page.
#   2. Fill in the boxes. Leave "Class code" blank to keep each class's code.
#   3. Click "Scan list" to see which classes the tool can see (nothing is copied).
#   4. Click "2. Start rollover". "Dry run" is on by default: it only lists what
#      it WOULD copy. Untick it to really copy.
#
# Setup (one time):
#   py -m pip install selenium
#
# Run:
#   py class_rollover.py
#
# class_rollover_config.json (created next to this file on first run) holds the
# button/menu text and the XPath guesses used to find things on the page. If a
# step can't find its target, that is the file to adjust.

import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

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
CONFIG_PATH = os.path.join(HERE, "class_rollover_config.json")

DEFAULT_CONFIG = {
    "classes_url": "https://admin.asapconnected.com/classes",
    "timeout_seconds": 15,
    # Folder (next to this script) where Chrome keeps its own saved login, so
    # you only have to sign into ASAP the first time. Delete it to log out.
    "profile_dir": "chrome_profile",
    # Text of the buttons / menu items
    "filters_button_text": "Filters",
    "copy_menu_text": "Copy this class",
    "copy_submit_text": "Copy class",
    # XPath guesses. Adjust if the tool can't find things.
    "row_xpath": "//table//tbody/tr[.//td]",
    "row_checkbox_xpath": ".//input[@type='checkbox']",
    "ellipsis_xpath": (
        "//button[normalize-space(.)='...' or normalize-space(.)='⋯' "
        "or contains(@aria-label,'More') or contains(@aria-label,'more') "
        "or contains(@class,'ellipsis') or contains(@class,'more')]"
    ),
    # Labels on the Copy class dialog
    "label_time_period": "Time Period",
    "label_start_date": "Start Date",
    "label_end_date": "End Date",
    "label_class_code": "Class Code",
    "label_copy_enrollments": "Copy Existing Enrollments",
    # Label of the time period control inside the Filters panel
    "filter_label_time_period": "Time Period",
}


def load_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return {**DEFAULT_CONFIG, **json.load(f)}


def xpath_literal(s):
    """Quote a string for use inside an XPath expression."""
    if "'" not in s:
        return f"'{s}'"
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in s.split("'")) + ")"


class Bot:
    """Selenium helpers (click/type retry logic adapted from the existing ASAP bot)."""

    def __init__(self, driver, cfg, log):
        self.driver, self.cfg, self.log = driver, cfg, log
        self.wait = WebDriverWait(driver, cfg["timeout_seconds"])

    # ----- low-level helpers -----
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

    def type_into(self, el, text, label="input"):
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
        el.click()
        el.send_keys(Keys.CONTROL, "a")
        el.send_keys(Keys.BACKSPACE)
        el.send_keys(text)
        el.send_keys(Keys.TAB)

    def click_text(self, text, tags="button | //a | //*[@role='menuitem'] | //li"):
        """Click the first visible clickable thing whose text contains `text`."""
        t = xpath_literal(text)
        xp = f"//button[contains(normalize-space(.), {t})] | //a[contains(normalize-space(.), {t})] " \
             f"| //*[@role='menuitem'][contains(normalize-space(.), {t})] " \
             f"| //li[contains(normalize-space(.), {t})] " \
             f"| //input[(@type='submit' or @type='button') and contains(@value, {t})]"
        el = self.wait.until(EC.element_to_be_clickable((By.XPATH, xp)))
        self.safe_click(el, text)

    def field_by_label(self, label):
        t = xpath_literal(label)
        lab = self.wait.until(EC.presence_of_element_located(
            (By.XPATH, f"//label[contains(normalize-space(.), {t})] "
                       f"| //*[self::span or self::div][normalize-space(.)={t}]")))
        target = lab.get_attribute("for")
        if target:
            return self.driver.find_element(By.ID, target)
        return lab.find_element(
            By.XPATH, "following::*[self::input or self::select or self::button "
                      "or @role='combobox' or @role='listbox'][1]")

    def pick_dropdown(self, label, value):
        """Choose `value` in a dropdown, whether it's a real <select> or a custom one."""
        el = self.field_by_label(label)
        if el.tag_name.lower() == "select":
            Select(el).select_by_visible_text(value)
            return
        self.safe_click(el, label)
        t = xpath_literal(value)
        opt = self.wait.until(EC.element_to_be_clickable((
            By.XPATH, f"//li[normalize-space(.)={t}] | //option[normalize-space(.)={t}] "
                      f"| //*[@role='option'][normalize-space(.)={t}] "
                      f"| //div[normalize-space(.)={t}][not(.//div)]")))
        self.safe_click(opt, value)

    def set_checkbox(self, label, want):
        box = self.field_by_label(label)
        if box.get_attribute("type") != "checkbox":
            # label text may sit right before the checkbox
            box = self.driver.find_element(
                By.XPATH, f"//*[contains(normalize-space(.), {xpath_literal(label)})]"
                          f"/following::input[@type='checkbox'][1]")
        if box.is_selected() != want:
            self.safe_click(box, label)

    def on_login_page(self):
        try:
            return bool(self.driver.find_elements(By.CSS_SELECTOR, "input[type='password']"))
        except Exception:
            return False

    # ----- page steps -----
    def step(self, what, fn, *a):
        """Run one step; on failure say WHICH step failed."""
        try:
            return fn(*a)
        except Exception as e:
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            raise RuntimeError(f"step '{what}' failed: {msg}") from e

    def apply_filter(self, time_period):
        self.step("click the Filters button", self.click_text, self.cfg["filters_button_text"])
        time.sleep(0.5)
        self.step(f"set filter time period to '{time_period}'",
                  self.pick_dropdown, self.cfg["filter_label_time_period"], time_period)
        time.sleep(1.5)  # let the list refresh

    def rows(self):
        return self.driver.find_elements(By.XPATH, self.cfg["row_xpath"])

    def row_name(self, row):
        text = (row.text or "").strip().splitlines()
        return text[0] if text else "(blank)"

    def matching_rows(self, name_filter):
        out = []
        for r in self.rows():
            if not r.is_displayed():
                continue
            if name_filter and name_filter.lower() not in (r.text or "").lower():
                continue
            out.append(r)
        return out

    def copy_one(self, row, opts):
        # 1. select the class
        boxes = row.find_elements(By.XPATH, self.cfg["row_checkbox_xpath"])
        self.safe_click(boxes[0] if boxes else row, "class row")
        # 2. ellipsis -> Copy this class
        ellipsis = self.wait.until(EC.element_to_be_clickable((By.XPATH, self.cfg["ellipsis_xpath"])))
        self.safe_click(ellipsis, "ellipsis button")
        self.click_text(self.cfg["copy_menu_text"])
        # 3. fill the Copy class dialog
        c = self.cfg
        if opts["new_period"]:
            self.pick_dropdown(c["label_time_period"], opts["new_period"])
        if opts["start"]:
            self.type_into(self.field_by_label(c["label_start_date"]), opts["start"], "start date")
        if opts["end"]:
            self.type_into(self.field_by_label(c["label_end_date"]), opts["end"], "end date")
        if opts["code"]:
            self.type_into(self.field_by_label(c["label_class_code"]), opts["code"], "class code")
        self.set_checkbox(c["label_copy_enrollments"], opts["enrollments"])
        # 4. submit
        self.click_text(c["copy_submit_text"])
        time.sleep(1.5)


class Worker(threading.Thread):
    """Owns the browser; Selenium is driven from this one thread."""

    def __init__(self, cfg, log, cmds):
        super().__init__(daemon=True)
        self.cfg, self.log, self.cmds = cfg, log, cmds

    def run(self):
        o = webdriver.ChromeOptions()
        o.add_experimental_option("detach", True)
        profile = os.path.join(HERE, self.cfg["profile_dir"])
        o.add_argument(f"--user-data-dir={profile}")
        try:
            driver = webdriver.Chrome(options=o)
        except Exception as e:
            self.log("Could not start Chrome. If another window from this tool is "
                     "still open, close it and try again.")
            self.log(f"  ({str(e).splitlines()[0] if str(e) else type(e).__name__})")
            return
        bot = Bot(driver, self.cfg, self.log)
        driver.get(self.cfg["classes_url"])
        time.sleep(2)
        if bot.on_login_page():
            self.log("Browser open. Log into ASAP (it will remember you next time), "
                     "then leave it on the Classes page.")
        else:
            self.log("Browser open. If you are not logged in yet, log into ASAP now.")
        while True:
            cmd = self.cmds.get()
            if cmd[0] == "quit":
                break
            try:
                if cmd[0] == "snap":
                    self.snapshot(bot)
                elif cmd[0] == "scan":
                    self.scan(bot, cmd[1])
                elif cmd[0] == "run":
                    self.rollover(bot, cmd[1])
            except Exception as e:
                self.log(f"ERROR: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
        try:
            driver.quit()
        except Exception:
            pass

    def snapshot(self, bot):
        """Save the current page's HTML and a screenshot, for debugging selectors."""
        stamp = time.strftime("%H%M%S")
        html = os.path.join(HERE, f"page_snapshot_{stamp}.html")
        png = os.path.join(HERE, f"page_snapshot_{stamp}.png")
        with open(html, "w", encoding="utf-8") as f:
            f.write(bot.driver.page_source)
        bot.driver.save_screenshot(png)
        self.log(f"Saved snapshot: {html}")
        self.log(f"Saved screenshot: {png}")
        self.log("Note: these files contain whatever is visible on the page. "
                 "Check them before sharing.")

    def filter_step(self, bot, opts):
        if bot.on_login_page():
            raise RuntimeError("Not logged in yet. Log into ASAP in the browser first.")
        if "/classes" not in bot.driver.current_url.lower():
            self.log("Going to the Classes page...")
            bot.driver.get(self.cfg["classes_url"])
            time.sleep(2)
            if bot.on_login_page():
                raise RuntimeError("Not logged in yet. Log into ASAP in the browser first.")
        if opts["filter_period"]:
            self.log(f"Filtering to time period: {opts['filter_period']}")
            bot.apply_filter(opts["filter_period"])
        else:
            self.log("No filter time period given; using the list as it is on screen.")

    def scan(self, bot, opts):
        self.filter_step(bot, opts)
        rows = bot.matching_rows(opts["name_filter"])
        self.log(f"Found {len(rows)} class(es):")
        for r in rows:
            self.log("  - " + bot.row_name(r))

    def rollover(self, bot, opts):
        self.filter_step(bot, opts)
        names = [bot.row_name(r) for r in bot.matching_rows(opts["name_filter"])]
        if opts["limit"]:
            names = names[:opts["limit"]]
        self.log(f"{len(names)} class(es) to roll over.")
        done = failed = 0
        for i, name in enumerate(names, 1):
            if opts["dry_run"]:
                self.log(f"[dry run] {i}/{len(names)}: would copy '{name}'")
                continue
            try:
                # Re-find the row each time: the list can refresh after a copy.
                row = next((r for r in bot.matching_rows(opts["name_filter"])
                            if bot.row_name(r) == name), None)
                if row is None:
                    raise RuntimeError("class not found in list")
                bot.copy_one(row, opts)
                done += 1
                self.log(f"OK   {i}/{len(names)}: {name}")
            except Exception as e:
                failed += 1
                self.log(f"FAIL {i}/{len(names)}: {name} ({str(e).splitlines()[0] if str(e) else type(e).__name__})")
                try:
                    bot.driver.get(self.cfg["classes_url"])
                    time.sleep(1.5)
                    self.filter_step(bot, opts)
                except Exception:
                    pass
        self.log(f"Done. {done} copied, {failed} failed." if not opts["dry_run"] else "Dry run done.")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ASAP Class Rollover")
        self.geometry("660x560")
        self.cfg = load_config()
        self.cmds, self.logq, self.worker = queue.Queue(), queue.Queue(), None

        form = ttk.LabelFrame(self, text="Rollover settings", padding=8)
        form.pack(fill="x", padx=8, pady=(8, 0))
        self.vars = {}
        fields = [
            ("filter_period", "Roll over FROM time period", "Fall Semester 25-26"),
            ("new_period", "Copy INTO time period", "Fall Semester 26-27"),
            ("start", "Start date", "9/8/2026"),
            ("end", "End date", "12/12/2026"),
            ("code", "Class code (blank = keep)", ""),
            ("name_filter", "Only classes containing (optional)", ""),
            ("limit", "Max classes (optional)", ""),
        ]
        for r, (key, label, default) in enumerate(fields):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky="w", pady=2)
            v = tk.StringVar(value=default)
            ttk.Entry(form, textvariable=v, width=34).grid(row=r, column=1, sticky="we", padx=8)
            self.vars[key] = v
        form.columnconfigure(1, weight=1)
        self.enroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(form, text="Copy existing enrollments (rolls students over)",
                        variable=self.enroll).grid(row=len(fields), column=0, columnspan=2, sticky="w", pady=(6, 0))

        bar = ttk.Frame(self, padding=(8, 8))
        bar.pack(fill="x")
        ttk.Button(bar, text="1. Open browser", command=self.open_browser).pack(side="left")
        ttk.Button(bar, text="Scan list", command=lambda: self.send("scan")).pack(side="left", padx=6)
        ttk.Button(bar, text="Save page snapshot", command=lambda: self.send("snap")).pack(side="left")
        ttk.Button(bar, text="2. Start rollover", command=lambda: self.send("run")).pack(side="left", padx=6)
        self.dry = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Dry run (don't copy anything)", variable=self.dry).pack(side="left", padx=10)

        self.out = scrolledtext.ScrolledText(self, state="disabled", height=14)
        self.out.pack(fill="both", expand=True, padx=8, pady=(0, 8))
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

    def open_browser(self):
        if self.worker and self.worker.is_alive():
            return
        self.worker = Worker(self.cfg, self.log, self.cmds)
        self.worker.start()

    def options(self):
        o = {k: v.get().strip() for k, v in self.vars.items()}
        o["enrollments"] = self.enroll.get()
        o["dry_run"] = self.dry.get()
        try:
            o["limit"] = int(o["limit"]) if o["limit"] else 0
        except ValueError:
            o["limit"] = 0
        return o

    def send(self, kind):
        if not (self.worker and self.worker.is_alive()):
            return messagebox.showinfo("Open browser first", "Click 'Open browser' and log into ASAP first.")
        o = self.options()
        if kind == "run" and not o["dry_run"]:
            if not messagebox.askyesno(
                    "Really copy classes?",
                    f"This will copy classes into '{o['new_period']}'"
                    f"{' and copy enrollments' if o['enrollments'] else ''}.\n\nContinue?"):
                return
        self.cmds.put((kind, o))

    def close(self):
        self.cmds.put(("quit",))
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
