# class_rollover.py
# Standalone tool: roll classes over in ASAP by copying them into a new time period.
#
# What it automates (the same steps you do by hand):
#   1. On https://admin.asapconnected.com/classes, click Filters and pick the
#      time period you want to roll over FROM. That gives a list of classes.
#   2. For each class it opens the class's detail page and reads the class days
#      (e.g. "Mo Tu We Th"), because the Copy dialog's day toggles can't be trusted.
#   3. It works out that class's new start/end dates: the first and last day the
#      class actually meets inside the new time period's first/last day.
#   4. It uses "Copy this class", fills the Copy class dialog (time period, dates,
#      optional class code, "Copy Existing Enrollments"), fixes the day toggles
#      to match the real class days, and clicks "Copy class".
#
# How to use it:
#   1. Click "1. Open browser", log into ASAP (it remembers you next time).
#   2. Fill in the boxes. Leave "Class code" blank to keep each class's code.
#   3. Click "Scan list" to see which classes it can see (nothing is copied).
#   4. Click "2. Start rollover". "Dry run" is on by default: it opens each class,
#      reads its days, and prints the dates it WOULD use, without copying.
#      Untick Dry run to really copy.
#
# Setup (one time):
#   py -m pip install selenium
#
# Run:
#   py class_rollover.py
#
# class_rollover_config.json (created next to this file on first run) holds the
# button text and the XPath guesses used to find things on the page. If a step
# can't find its target, that is the file to adjust.

import csv
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import filedialog, messagebox, scrolledtext, ttk

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
)
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "class_rollover_config.json")

DAY_CODES = {"Mo": 0, "Tu": 1, "We": 2, "Th": 3, "Fr": 4, "Sa": 5, "Su": 6}
DAY_ORDER = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]

DEFAULT_CONFIG = {
    "classes_url": "https://admin.asapconnected.com/classes",
    # Where the tool looks up a time period's first/last day by name
    "terms_url": "https://admin.asapconnected.com/setup-term",
    "timeout_seconds": 15,
    # Folder (next to this script) where Chrome keeps its own saved login, so
    # you only have to sign into ASAP the first time. Delete it to log out.
    "profile_dir": "chrome_profile",
    "org_id": "",
    # Text of the buttons / menu items
    "filters_trigger_xpath": "//dt[contains(@class,'filters-trigger')]/a",
    "copy_menu_text": "Copy this class",
    "copy_submit_text": "Copy class",
    # XPath guesses. Adjust if the tool can't find things.
    "grid_row_xpath": "//kendo-grid-list//table[contains(@class,'k-grid-table')]//tbody/tr[@role='row']",
    "details_menu_text": "View details",
    # On a class detail page: the element that reads like "Mo Tu We Th"
    "days_xpath": "//span[contains(@class,'calendar') and contains(@class,'span-info')]",
    # The Copy class popup (found by its Close / Copy class buttons)
    "dialog_xpath": "//form[.//kendo-dialog-actions]",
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


# ----- pure date logic (no browser needed) -----------------------------------

def parse_date(text):
    """M/D/YYYY, or M/D/YY as shown on ASAP's Terms page."""
    text = text.strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"'{text}' is not a date like 1/4/2027")


def fmt_date(d):
    return f"{d.month}/{d.day}/{d.year}"


def parse_skip_dates(text):
    out = set()
    for part in re.split(r"[,\s;]+", text or ""):
        if part:
            out.add(parse_date(part))
    return out


def parse_days(text):
    """'Mo Tu We Th' -> {'Mo','Tu','We','Th'}"""
    return set(re.findall(r"\b(Mo|Tu|We|Th|Fr|Sa|Su)\b", text or ""))


def plan_dates(days, first, last, skip=()):
    """First and last date inside [first, last] on which the class meets."""
    wanted = {DAY_CODES[d] for d in days}
    if not wanted:
        raise ValueError("class has no meeting days")
    meets = []
    d = first
    while d <= last:
        if d.weekday() in wanted and d not in skip:
            meets.append(d)
        d += timedelta(days=1)
    if not meets:
        raise ValueError("class never meets inside that date range")
    return meets[0], meets[-1]


def norm_text(s):
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def date_warnings(days, start, end):
    """Plain-English notes when a schedule date doesn't fall on a class day."""
    wanted = {DAY_CODES[d] for d in days}
    meets = " ".join(d for d in DAY_ORDER if d in days)
    out = []
    if start > end:
        out.append("start date is after the end date")
    for label, d in (("start", start), ("end", end)):
        if d.weekday() not in wanted:
            out.append(f"{label} date {fmt_date(d)} is a {DAY_ORDER[d.weekday()]} but the class meets {meets}")
    return out


GRID_DEFAULT_COLUMNS = {"name": 1, "code": 3, "period": 4, "days": 5, "instructor": 11,
                        "status": 2, "start_time": 6, "end_time": 7, "start_date": 8, "end_date": 9,
                        "location": 10, "open": 12, "capacity": 13}
GRID_HEADERS = {"name": "name", "code": "code", "period": "time period",
                "days": "days", "instructor": "instructor", "start_time": "start time",
                "end_time": "end time", "location": "location", "capacity": "capacity",
                "status": "status", "start_date": "start date", "end_date": "end date", "open": "open"}


def column_map(titles):
    """Grid header texts -> {field: column index}, falling back to the usual layout."""
    titles = [norm_text(t) for t in titles or []]
    return {k: (titles.index(v) if v in titles else GRID_DEFAULT_COLUMNS[k])
            for k, v in GRID_HEADERS.items()}


def make_record(cells, cols):
    """One class from a grid row's cell texts."""
    get = lambda k: cells[cols[k]] if cols[k] < len(cells) else ""
    rec = {k: get(k) for k in GRID_HEADERS}
    rec["text"] = " ".join(cells)
    rec["key"] = (rec["code"], rec["name"], rec["instructor"])
    return rec


COMPARE_FIELDS = [("code", "class code"), ("days", "days"), ("start_time", "start time"),
                  ("end_time", "end time"), ("location", "location"), ("capacity", "capacity"),
                  ("status", "status")]


def student_counts(x, y):
    """(students in x, students in y) = capacity minus open seats, or None if unreadable."""
    def num(v):
        m = re.search(r"\d+", v or "")
        return int(m.group()) if m else None
    cx, ox, cy, oy = num(x["capacity"]), num(x["open"]), num(y["capacity"]), num(y["open"])
    if None in (cx, ox, cy, oy):
        return None
    return cx - ox, cy - oy


def compare_classes(src, dst):
    """Compare two class lists (from / into).

    Returns (only_in_src, only_in_dst, differences, students). Classes are matched by
    name + instructor. `differences` is a list of (record_from, record_into, [(label, from_value, into_value), ...])
    for matched classes whose details differ; `students` is a list of
    (record_from, record_into, students_from, students_into) where the counts differ.
    """
    def keyed(recs):
        d = {}
        for r in recs:
            d.setdefault((norm_text(r["name"]), norm_text(r["instructor"])), []).append(r)
        return d
    a, b = keyed(src), keyed(dst)
    only_src, only_dst, diffs, students = [], [], [], []
    for k in sorted(set(a) | set(b)):
        xs = sorted(a.get(k, []), key=lambda r: r["code"])
        ys = sorted(b.get(k, []), key=lambda r: r["code"])
        for i in range(max(len(xs), len(ys))):
            if i >= len(ys):
                only_src.append(xs[i])
            elif i >= len(xs):
                only_dst.append(ys[i])
            else:
                x, y = xs[i], ys[i]
                notes = []
                for f, label in COMPARE_FIELDS:
                    if f == "days":
                        same = set(parse_days(x[f])) == set(parse_days(y[f]))
                    else:
                        same = norm_text(x[f]) == norm_text(y[f])
                    if not same:
                        notes.append((label, x[f], y[f]))
                if notes:
                    diffs.append((x, y, notes))
                counts = student_counts(x, y)
                if counts and counts[0] != counts[1]:
                    students.append((x, y, counts[0], counts[1]))
    return only_src, only_dst, diffs, students


def match_class(entry, classes):
    """Find the listed class for one schedule row, by class name + instructor.

    `classes` is a list of records (see make_record). The instructor matches when
    every word of it appears in the class's instructor, so 'Whitted' and
    'Yolanda Whitted' both work.
    """
    n = norm_text(entry["name"])
    hits = [c for c in classes if n and n in norm_text(c["text"])]
    exact = [c for c in hits if norm_text(c["name"]) == n]
    hits = exact or hits
    words = [w for w in re.split(r"[^a-z']+", norm_text(entry["instructor"])) if len(w) > 1]
    return [c for c in hits if all(w in norm_text(c["instructor"]) for w in words)]


def read_schedule(path):
    """Read the schedule CSV: class name, instructor, start date, end date, optional class code."""
    def pick(row, *keys):
        return next((row[k] for k in keys if row.get(k)), "")
    out = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for i, raw in enumerate(csv.DictReader(f), 2):
            row = {re.sub(r"[^a-z]+", "_", (k or "").strip().lower()).strip("_"): (v or "").strip()
                   for k, v in raw.items()}
            if not any(row.values()):
                continue
            name = pick(row, "class_name", "class", "name", "course_name", "course")
            if not name:
                raise ValueError(f"row {i}: no class name")
            start = pick(row, "start_date", "start", "begin_date", "begin")
            end = pick(row, "end_date", "end", "last_day", "finish")
            if not start or not end:
                raise ValueError(f"row {i} ({name}): needs both a start date and an end date")
            try:
                start, end = parse_date(start), parse_date(end)
            except ValueError as e:
                raise ValueError(f"row {i} ({name}): {e}")
            out.append({"name": name,
                        "instructor": pick(row, "instructor", "teacher", "staff"),
                        "start": start, "end": end,
                        "code": pick(row, "class_code", "new_class_code", "code")})
    if not out:
        raise ValueError("the schedule file has no rows")
    return out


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

    def js_click(self, el):
        self.driver.execute_script("arguments[0].click();", el)

    def type_into(self, el, text):
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
        el.click()
        el.send_keys(Keys.CONTROL, "a")
        el.send_keys(Keys.BACKSPACE)
        el.send_keys(text)
        el.send_keys(Keys.TAB)

    def click_text(self, text):
        """Click the first visible clickable thing whose text contains `text`."""
        t = xpath_literal(text)
        xp = (f"//button[contains(normalize-space(.), {t})] | //a[contains(normalize-space(.), {t})] "
              f"| //*[@role='menuitem'][contains(normalize-space(.), {t})] "
              f"| //li[contains(normalize-space(.), {t})] "
              f"| //input[(@type='submit' or @type='button') and contains(@value, {t})]")
        el = self.wait.until(EC.element_to_be_clickable((By.XPATH, xp)))
        self.safe_click(el, text)

    def field_by_label(self, label):
        low = xpath_literal(label.lower())
        norm = "translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')"
        lab = self.wait.until(EC.presence_of_element_located(
            (By.XPATH, f"//label[contains({norm}, {low})] | //th[contains({norm}, {low})] "
                       f"| //*[self::span or self::div][{norm}={low}]")))
        target = lab.get_attribute("for")
        if target:
            return self.driver.find_element(By.ID, target)
        return lab.find_element(
            By.XPATH, "following::*[self::input or self::select or self::button "
                      "or @role='combobox' or @role='listbox'][1]")

    def click_option(self, value):
        """Click the visible list item whose text is `value` (exact match first)."""
        t = xpath_literal(value)
        exact = (f"//li[normalize-space(.)={t}] | //*[@role='option'][normalize-space(.)={t}] "
                 f"| //option[normalize-space(.)={t}]")
        loose = f"//li[contains(normalize-space(.), {t})] | //*[@role='option'][contains(normalize-space(.), {t})]"

        def find(d):
            for xp in (exact, loose):
                for e in d.find_elements(By.XPATH, xp):
                    if e.is_displayed():
                        return e
            return None
        opt = self.wait.until(find)
        self.safe_click(opt, value)

    def pick_dropdown(self, label, value):
        """Choose `value` in a dropdown, whether it's a real <select> or a custom one."""
        el = self.field_by_label(label)
        if el.tag_name.lower() == "select":
            Select(el).select_by_visible_text(value)
            return
        self.safe_click(el, label)
        t = xpath_literal(value)
        self.click_option(value)

    def set_checkbox(self, label, want):
        box = self.field_by_label(label)
        if box.get_attribute("type") != "checkbox":
            box = self.driver.find_element(
                By.XPATH, f"//*[contains(normalize-space(.), {xpath_literal(label)})]"
                          f"/following::input[@type='checkbox'][1]")
        if box.is_selected() != want:
            self.safe_click(box, label)

    def step(self, what, fn, *a):
        """Run one step; on failure say WHICH step failed."""
        try:
            return fn(*a)
        except Exception as e:
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            raise RuntimeError(f"step '{what}' failed: {msg}") from e

    def on_login_page(self):
        try:
            return bool(self.driver.find_elements(
                By.CSS_SELECTOR, "input[type='password'], input#org"))
        except Exception:
            return False

    # ----- Terms page -----
    def lookup_term(self, name):
        """Open the Terms page and return (first_day, last_day) of the time period `name`."""
        self.driver.get(self.cfg["terms_url"])
        cells = "//td[@data-col-name='Description']//a"
        self.wait.until(EC.presence_of_element_located((By.XPATH, cells)))
        match = f"{cells}[normalize-space(.)={xpath_literal(name)}]"
        next_xp = "(//nav[contains(@class,'pagination')])[last()]//li[contains(@class,'next')]/a"
        for _ in range(60):
            hits = [e for e in self.driver.find_elements(By.XPATH, match) if e.is_displayed()]
            if hits:
                row = hits[0].find_element(By.XPATH, "./ancestor::tr[1]")
                get = lambda col: row.find_element(
                    By.XPATH, f".//td[@data-col-name='{col}']").text.strip()
                return parse_date(get("StartDate")), parse_date(get("EndDate"))
            first = self.driver.find_elements(By.XPATH, cells)[0].text
            nxt = self.driver.find_elements(By.XPATH, next_xp)
            if not nxt:
                break
            self.safe_click(nxt[0], "Next page")
            try:
                WebDriverWait(self.driver, 5).until(
                    lambda d: d.find_elements(By.XPATH, cells)[0].text != first)
            except Exception:
                break  # page didn't change: we were on the last page
        raise RuntimeError(f"time period '{name}' not found on the Terms page")

    # ----- classes list -----
    def open_filters(self):
        trigger = self.wait.until(EC.element_to_be_clickable((By.XPATH, self.cfg["filters_trigger_xpath"])))
        self.safe_click(trigger, "Filters")
        time.sleep(0.5)

    def set_filter(self, placeholder, value):
        """Type into one of the Filters panel combo boxes (found by placeholder) and pick the match."""
        xp = f"//kendo-combobox//input[@placeholder={xpath_literal(placeholder)}]"
        found = self.driver.find_elements(By.XPATH, xp)
        if not found or not found[0].is_displayed():
            self.open_filters()
            found = self.driver.find_elements(By.XPATH, xp)
        if not found:
            raise RuntimeError(f"no '{placeholder}' filter box found")
        box = found[0]
        self.safe_click(box, placeholder)
        box.send_keys(Keys.CONTROL, "a")
        box.send_keys(value)
        time.sleep(0.6)
        self.click_option(value)
        time.sleep(1.5)  # let the list refresh

    def apply_filters(self, period, instructor):
        if period:
            self.step(f"set filter time period to '{period}'", self.set_filter, "Time Period", period)
        if instructor:
            self.step(f"set filter instructor to '{instructor}'", self.set_filter, "Instructor", instructor)

    # ----- the classes list (a Kendo grid: scrolls, and has pages) -----
    def grid_rows(self):
        return self.driver.find_elements(By.XPATH, self.cfg["grid_row_xpath"])

    def first_row_text(self):
        rows = self.grid_rows()
        return rows[0].text if rows else ""

    def read_rows(self):
        """[(record, row_element)] for the rows currently drawn in the grid."""
        titles = self.driver.execute_script(
            "return Array.from(document.querySelectorAll('kendo-grid .k-grid-header th'))"
            ".map(th => (th.innerText || '').trim());")
        cols = column_map(titles)
        rows = self.grid_rows()
        cells = self.driver.execute_script(
            "return arguments[0].map(tr => Array.from(tr.querySelectorAll('td[role=\"gridcell\"]'))"
            ".map(td => (td.innerText || '').trim()));", rows)
        return [(make_record(c, cols), r) for r, c in zip(rows, cells)]

    def scroll_grid(self, to_top=False):
        """Scroll the grid body down a bit (or to the top). False once it can't go further."""
        moved = self.driver.execute_script(
            "const g = document.querySelector('kendo-grid .k-grid-content');"
            "if (!g) return false;"
            "if (arguments[0]) { g.scrollTop = 0; return true; }"
            "const before = g.scrollTop; g.scrollTop = before + g.clientHeight * 0.8;"
            "return g.scrollTop > before;", to_top)
        time.sleep(0.4)
        return bool(moved)

    def walk_page(self, visit):
        """Call visit(record, row) for every row on this page, scrolling through it.
        Stops early (returning True) as soon as visit returns True."""
        self.scroll_grid(True)
        seen = set()
        while True:
            for rec, row in self.read_rows():
                if rec["key"] in seen:
                    continue
                seen.add(rec["key"])
                if visit(rec, row):
                    return True
            if not self.scroll_grid():
                return False

    def pager_click(self, title):
        """Click a page button ('Go to the next page', ...). False if it is disabled/missing."""
        btn = self.driver.find_elements(By.XPATH, f"//kendo-datapager//button[@title={xpath_literal(title)}]")
        if not btn or "k-state-disabled" in (btn[0].get_attribute("class") or ""):
            return False
        before = self.first_row_text()
        self.safe_click(btn[0], title)
        try:
            WebDriverWait(self.driver, 8).until(lambda d: self.first_row_text() != before)
        except Exception:
            pass
        time.sleep(0.4)
        return True

    def list_classes(self, name_filter=""):
        """Records for every class in the (filtered) list, across all pages."""
        out = []
        # several values separated by commas / semicolons / new lines: a class matches any of them
        wanted = [w.strip().lower() for w in re.split(r"[,;\n]+", name_filter or "") if w.strip()]

        def add(rec, _row):
            text = rec["text"].lower()
            if not wanted or any(w in text for w in wanted):
                out.append(rec)
            return False
        self.pager_click("Go to the first page")
        for _ in range(100):
            self.walk_page(add)
            if not self.pager_click("Go to the next page"):
                break
        return out

    def open_class(self, rec):
        """Find `rec` in the list (on any page) and open its details page."""
        menu = xpath_literal(self.cfg["details_menu_text"])
        opened = []

        def visit(r, row):
            if r["key"] != rec["key"]:
                return False
            self.js_click(row.find_element(By.XPATH, f".//a[normalize-space(.)={menu}]"))
            opened.append(True)
            return True
        self.pager_click("Go to the first page")
        for _ in range(100):
            if self.walk_page(visit):
                break
            if not self.pager_click("Go to the next page"):
                break
        if not opened:
            raise RuntimeError("could not find the class in the list again")
        self.wait.until(lambda d: "/classes/detail/" in d.current_url)

    # ----- one class -----
    def read_class_days(self):
        el = self.wait.until(EC.presence_of_element_located((By.XPATH, self.cfg["days_xpath"])))
        text = self.driver.execute_script("return arguments[0].innerText || arguments[0].textContent;", el)
        days = parse_days(text)
        if not days:
            raise RuntimeError(f"could not read class days (saw '{text}')")
        return days

    # ----- the Copy class popup -----
    def dialog(self):
        return self.wait.until(EC.visibility_of_element_located((By.XPATH, self.cfg["dialog_xpath"])))

    def set_time_period(self, dlg, value):
        wrap = dlg.find_element(
            By.XPATH, ".//kendo-dropdownlist[@formcontrolname='TimePeriodId']//span[contains(@class,'k-dropdown-wrap')]")
        current = (wrap.text or "").strip()
        if current.lower() == value.strip().lower():
            return
        # The list is filled in after the page finishes loading, so it can be empty
        # at first. Open it, wait for the real choice, and retry a few times.
        last = None
        for attempt in range(4):
            time.sleep(1.5 if attempt else 0.5)
            try:
                self.safe_click(wrap, "time period")
                t = xpath_literal(value)
                WebDriverWait(self.driver, 6).until(lambda d: any(
                    e.is_displayed() for e in d.find_elements(
                        By.XPATH, f"//li[normalize-space(.)={t}] | //*[@role='option'][normalize-space(.)={t}]")))
                self.click_option(value)
                break
            except Exception as e:
                last = e
                try:
                    self.driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
                except Exception:
                    pass
        else:
            try:
                opts_seen = self.driver.execute_script(
                    "return [...document.querySelectorAll('li[role=option], kendo-popup li')]"
                    ".map(e=>(e.textContent||'').trim()).filter(x=>x).slice(0,40);")
                self.log("  Time Period list showed: " + (", ".join(opts_seen) if opts_seen else "(empty)"))
            except Exception:
                pass
            raise RuntimeError(f"'{value}' never showed up in the Time Period list "
                               f"(is the name exactly as in ASAP?) {type(last).__name__}")
        time.sleep(0.3)
        now = (wrap.text or "").strip()
        if now.lower() != value.strip().lower():
            raise RuntimeError(f"time period shows '{now}' instead of '{value}'")

    def set_date(self, dlg, control, d):
        """Type a date into a Kendo date box (segments: month, day, year)."""
        inp = dlg.find_element(By.XPATH, f".//kendo-datepicker[@formcontrolname='{control}']//input")
        self.safe_click(inp, control)
        for _ in range(4):  # make sure we start on the first (month) segment
            inp.send_keys(Keys.ARROW_LEFT)
        inp.send_keys(f"{d.month:02d}{d.day:02d}{d.year}")
        time.sleep(0.3)
        shown = inp.get_attribute("value") or ""
        nums = [int(x) for x in re.findall(r"\d+", shown)][:3]
        if nums != [d.month, d.day, d.year]:
            raise RuntimeError(f"date box shows '{shown}' instead of {fmt_date(d)}")

    def day_link(self, dlg, code):
        return dlg.find_element(By.XPATH, f".//asap-day-of-week//a[normalize-space(.)='{code}']")

    def dialog_day_state(self, dlg):
        return {c: "active" in (self.day_link(dlg, c).get_attribute("class") or "").split()
                for c in DAY_ORDER}

    def fix_day_toggles(self, dlg, days):
        before = self.dialog_day_state(dlg)
        self.log("  dialog had days: " + (" ".join(c for c in DAY_ORDER if before[c]) or "(none)"))
        for c in DAY_ORDER:
            if before[c] != (c in days):
                self.js_click(self.day_link(dlg, c))
                time.sleep(0.2)
        after = self.dialog_day_state(dlg)
        bad = [c for c in DAY_ORDER if after[c] != (c in days)]
        if bad:
            locked = [c for c in bad if "disabled-day-of-week" in (self.day_link(dlg, c).get_attribute("class") or "")]
            extra = f" (ASAP marks {', '.join(locked)} as disabled)" if locked else ""
            raise RuntimeError("could not set day toggles for " + ", ".join(bad) + extra)

    def set_enrollments(self, dlg, want):
        box = dlg.find_element(By.XPATH, ".//input[@formcontrolname='CopyEnrollments']")
        if box.is_selected() != want:
            self.safe_click(box, "Copy existing enrollments")

    def resolve_dates(self, days, opts, start, end):
        """Use the schedule's dates if given, otherwise work them out from the class days."""
        if start and end:
            for note in date_warnings(days, start, end):
                self.log("  note: " + note)
            return start, end
        return plan_dates(days, opts["first_day"], opts["last_day"], opts["skip"])

    def copy_class(self, opts, start=None, end=None, code=""):
        """Copy the class whose details page is open."""
        c = self.cfg
        days = self.step("read class days", self.read_class_days)
        start, end = self.resolve_dates(days, opts, start, end)
        code = code or opts["code"]
        day_text = " ".join(d for d in DAY_ORDER if d in days)
        self.log(f"  days {day_text} -> start {fmt_date(start)}, end {fmt_date(end)}")
        # Open "Copy this class". The menu item can be hidden until the ellipsis
        # is clicked, so click it directly with JavaScript.
        t = xpath_literal(c["copy_menu_text"])
        # ASAP is flaky here: the ellipsis menu can be missing, and the Time Period
        # list can stay empty. Either way, refreshing the class page fixes it, so
        # try the whole "open the popup and pick the period" part a few times.
        dlg = None
        for round_ in range(3):
            try:
                item = None
                for attempt in range(4):
                    try:
                        item = WebDriverWait(self.driver, 8).until(EC.presence_of_element_located(
                            (By.XPATH, f"//a[normalize-space(.)={t}]")))
                        break
                    except Exception:
                        if attempt < 3:
                            self.log("  the menu is missing; refreshing the page...")
                            self.driver.refresh()
                            time.sleep(2)
                if item is None:
                    seen = self.driver.execute_script(
                        "return [...document.querySelectorAll('class-detail-header li a, .options li a')]"
                        ".map(a=>(a.textContent||'').trim()).filter(x=>x);")
                    self.log(f"  page: {self.driver.current_url}")
                    self.log("  menu items on this page: " + (", ".join(seen) if seen else "(none found)"))
                    raise RuntimeError("could not find 'Copy this class' on the class page")
                self.js_click(item)
                dlg = self.dialog()
                if opts["new_period"]:
                    self.set_time_period(dlg, opts["new_period"])
                break
            except Exception as e:
                if round_ == 2:
                    raise RuntimeError(f"could not open the Copy class popup and set the time period: "
                                       f"{str(e).splitlines()[0] if str(e) else type(e).__name__}")
                self.log("  the Copy popup did not load properly; refreshing the page and trying again...")
                self.driver.refresh()
                time.sleep(3)
        self.step("set start date", self.set_date, dlg, "StartDate", start)
        self.step("set end date", self.set_date, dlg, "EndDate", end)
        if code:
            box = dlg.find_element(By.XPATH, ".//kendo-textbox[@formcontrolname='ClassCode']//input")
            self.step("set class code", self.type_into, box, code)
        if opts["fix_days"]:
            self.step("fix day toggles", self.fix_day_toggles, dlg, days)
        self.step("set copy enrollments", self.set_enrollments, dlg, opts["enrollments"])
        submit = xpath_literal(c["copy_submit_text"])
        btn = dlg.find_element(By.XPATH, f".//kendo-dialog-actions//button[normalize-space(.)={submit}]")
        self.step("click Copy class", self.safe_click, btn, "Copy class")
        try:
            self.wait.until(EC.invisibility_of_element(dlg))
        except Exception:
            raise RuntimeError("the Copy class popup did not close (ASAP may have shown an error)")
        time.sleep(1)
        self.verify_copy(opts, days, start, end)

    def click_tab(self, text, scope="//"):
        t = xpath_literal(text)
        el = self.wait.until(EC.presence_of_element_located(
            (By.XPATH, f"{scope}nav[contains(@class,'tabs')]//li[contains(@class,'tab')]/a[normalize-space(.)={t}]")))
        self.js_click(el)

    def fix_saved_days(self, days):
        """On a saved class: Details > Schedule > Edit, set the day toggles, Save Changes."""
        d = self.driver
        self.click_tab("Details", "//class-detail//div[contains(@class,'tab-container')]/asap-lazy-tabs/")
        time.sleep(0.5)
        self.click_tab("Schedule", "//class-detail-tab-container//")
        edit = self.wait.until(EC.presence_of_element_located(
            (By.XPATH, "//class-schedule-tab//a[contains(@class,'edit')]")))
        self.js_click(edit)
        self.wait.until(EC.presence_of_element_located((By.XPATH, "//class-schedule-edit//asap-day-of-week")))
        time.sleep(0.5)

        def link(c):
            return d.find_element(By.XPATH, f"//class-schedule-edit//asap-day-of-week//a[normalize-space(.)='{c}']")

        def state():
            return {c: "active" in (link(c).get_attribute("class") or "").split() for c in DAY_ORDER}
        before = state()
        for c in DAY_ORDER:
            if before[c] != (c in days):
                self.js_click(link(c))
                time.sleep(0.2)
        after = state()
        bad = [c for c in DAY_ORDER if after[c] != (c in days)]
        if bad:
            cancel = d.find_elements(By.XPATH, "//class-schedule-edit//a[contains(@class,'cancel')]")
            if cancel:
                self.js_click(cancel[0])
            raise RuntimeError("could not set day toggles for " + ", ".join(bad))
        # Click Save Changes like a person would (a real click; a script click was
        # ignored once). If the "Schedule alert" popup doesn't appear, click again.
        time.sleep(0.5)
        dlg = None
        for attempt in range(3):
            save = d.find_element(By.XPATH, "//class-schedule-edit//a[contains(@class,'save')]")
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", save)
                time.sleep(0.3)
                ActionChains(d).move_to_element(save).pause(0.2).click().perform()
            except Exception:
                self.js_click(save)
            try:
                dlg = WebDriverWait(d, 5).until(EC.presence_of_element_located(
                    (By.XPATH, "//kendo-dialog[.//input[@id='future1']]")))
                break
            except Exception:
                self.log("  Save Changes did not open the popup; trying again...")
        if dlg is None:
            raise RuntimeError("Save Changes never opened the Schedule alert popup")
        # ASAP asks which classes to apply the change to; choose past and future
        time.sleep(0.5)
        self.js_click(dlg.find_element(By.ID, "future1"))
        time.sleep(0.3)
        self.js_click(dlg.find_element(
            By.XPATH, ".//kendo-dialog-actions//button[normalize-space(.)='Update schedule']"))
        # ASAP may then show "Schedule conflicts" (instructor/room already booked
        # at those times). Answer Yes, same as doing it by hand.
        yes_xp = "//kendo-dialog[.//schedule-conflicts]//kendo-dialog-actions//button[normalize-space(.)='Yes']"
        try:
            yes = WebDriverWait(d, 8).until(lambda x: next(
                (b for b in x.find_elements(By.XPATH, yes_xp) if b.is_displayed()), None))
            self.log("  ASAP listed schedule conflicts; answering Yes.")
            time.sleep(0.5)
            self.js_click(yes)
        except Exception:
            pass  # no conflicts popup this time
        # wait for the edit form to go away and the read-only view to return
        WebDriverWait(d, 15).until(lambda x: not x.find_elements(By.XPATH, "//class-schedule-edit"))
        time.sleep(1)
        # header should now show the corrected days
        WebDriverWait(d, 10).until(lambda x: set(self.read_class_days()) == set(days))

    def verify_copy(self, opts, days, start, end):
        """After copying, ASAP shows the new class. Check its days and dates."""
        try:
            period = opts["new_period"]
            if period:
                t = xpath_literal(period)
                WebDriverWait(self.driver, 25).until(EC.presence_of_element_located(
                    (By.XPATH, f"//span[contains(@class,'span-info')][contains(normalize-space(.), {t})]")))
            got = self.read_class_days()
            span = self.driver.execute_script(
                "var e=[...document.querySelectorAll('span.span-info')].find(s=>/\\d+\\/\\d+\\/\\d+\\s*-/.test(s.innerText));"
                "return e ? e.innerText : '';")
        except Exception:
            self.log("  (could not read the new class to double-check it; please look at it in ASAP)")
            return
        want_days = " ".join(d for d in DAY_ORDER if d in days)
        got_days = " ".join(d for d in DAY_ORDER if d in got)
        if set(got) != set(days):
            self.log(f"  ASAP saved the new class with days '{got_days}' (should be '{want_days}'). Fixing...")
            try:
                self.fix_saved_days(days)
                again = self.read_class_days()
                if set(again) == set(days):
                    self.log("  days fixed.")
                else:
                    self.log("  WARNING: days still read '" + " ".join(d for d in DAY_ORDER if d in again)
                             + f"' (should be '{want_days}'). Fix it in ASAP.")
            except Exception as e:
                self.log(f"  WARNING: could not fix the days ({type(e).__name__}: "
                         f"{str(e).splitlines()[0] if str(e) else ''}). Fix it in ASAP.")
        want = f"{fmt_date(start)} - {fmt_date(end)}"
        if span and re.sub(r"\s+", "", span) != re.sub(r"\s+", "", want):
            self.log(f"  WARNING: the new class dates read '{span.strip()}' but should be '{want}'.")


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
        restored = self.load_state(driver)
        driver.get(self.cfg["classes_url"])
        time.sleep(2)
        org = str(self.cfg.get("org_id") or "").strip()
        if org:
            try:
                box = driver.find_elements(By.CSS_SELECTOR, "input#org")
                if box:
                    box[0].send_keys(org)
                    driver.find_element(By.ID, "continue").click()
                    self.log("Filled in the organization ID. Finish logging in now.")
                elif restored:
                    self.log("Restored your saved login.")
            except Exception:
                pass
        self.log("Browser open. If you are not logged in yet, log into ASAP now.")
        while True:
            try:
                cmd = self.cmds.get(timeout=15)
            except queue.Empty:
                self.save_state(driver)
                continue
            if cmd[0] == "quit":
                self.save_state(driver)
                break
            try:
                if cmd[0] == "snap":
                    self.snapshot(bot)
                elif cmd[0] == "scan":
                    self.scan(bot, cmd[1])
                elif cmd[0] == "compare":
                    self.compare(bot, cmd[1])
                elif cmd[0] == "run":
                    self.rollover(bot, cmd[1])
            except Exception as e:
                self.log(f"ERROR: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
            self.save_state(driver)
        try:
            driver.quit()
        except Exception:
            pass

    def _state_path(self):
        return os.path.join(HERE, self.cfg["profile_dir"], "session_state.json")

    def save_state(self, driver):
        """Remember cookies + browser storage so the login survives closing Chrome."""
        try:
            if "asapconnected.com" not in driver.current_url:
                return
            if driver.find_elements(By.CSS_SELECTOR, "input[type='password'], input#org"):
                return
            data = {
                "cookies": driver.get_cookies(),
                "local": driver.execute_script("return JSON.stringify(window.localStorage);"),
                "session": driver.execute_script("return JSON.stringify(window.sessionStorage);"),
            }
            os.makedirs(os.path.dirname(self._state_path()), exist_ok=True)
            with open(self._state_path(), "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception:
            pass

    def load_state(self, driver):
        """Put the saved login back. Returns True if something was restored."""
        try:
            with open(self._state_path(), encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return False
        try:
            driver.get(self.cfg["terms_url"].split("/setup-term")[0] + "/")
            time.sleep(1)
            for c in data.get("cookies", []):
                c = {k: v for k, v in c.items() if k in
                     ("name", "value", "path", "domain", "secure", "httpOnly", "expiry")}
                c.setdefault("expiry", int(time.time()) + 8 * 3600)
                try:
                    driver.add_cookie(c)
                except Exception:
                    c.pop("domain", None)
                    try:
                        driver.add_cookie(c)
                    except Exception:
                        pass
            for store, key in (("localStorage", "local"), ("sessionStorage", "session")):
                try:
                    driver.execute_script(
                        "var d=JSON.parse(arguments[0]||'{}');"
                        "for (var k in d) window[arguments[1]].setItem(k,d[k]);",
                        data.get(key) or "{}", store)
                except Exception:
                    pass
            return True
        except Exception:
            return False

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

    def filter_step(self, bot, opts, quiet=False):
        """Get to the Classes list with the time period / instructor filters applied."""
        if bot.on_login_page():
            raise RuntimeError("Not logged in yet. Log into ASAP in the browser first.")
        url = bot.driver.current_url.lower()
        if "/classes" not in url or "/detail/" in url:
            if not quiet:
                self.log("Going to the Classes page...")
            bot.driver.get(self.cfg["classes_url"])
            time.sleep(2)
            if bot.on_login_page():
                raise RuntimeError("Not logged in yet. Log into ASAP in the browser first.")
        if opts["filter_period"] or opts["instructor"]:
            if not quiet:
                self.log("Filtering: " + ", ".join(
                    x for x in (f"time period '{opts['filter_period']}'" if opts["filter_period"] else "",
                                f"instructor '{opts['instructor']}'" if opts["instructor"] else "") if x))
            bot.apply_filters(opts["filter_period"], opts["instructor"])
        elif not quiet:
            self.log("No filters given; using the list as it is on screen.")
        try:
            bot.wait.until(lambda d: bot.grid_rows())
        except Exception:
            pass

    def scan(self, bot, opts):
        self.filter_step(bot, opts)
        classes = bot.list_classes(opts["name_filter"])
        self.log(f"Found {len(classes)} class(es):")
        for c in classes:
            self.log(f"  - {c['name']}  {c['code']}  {c['instructor']}  {c['days']}")

    def compare(self, bot, opts):
        if not (opts["filter_period"] and opts["new_period"]):
            raise RuntimeError("fill in both the 'from' and the 'into' time period to compare")
        lists = []
        for label, period in (("from", opts["filter_period"]), ("into", opts["new_period"])):
            self.log(f"Reading the classes in '{period}' ({label})...")
            self.filter_step(bot, dict(opts, filter_period=period), quiet=True)
            lists.append(bot.list_classes(opts["name_filter"]))
        src, dst = lists
        self.log(f"{len(src)} class(es) in '{opts['filter_period']}', "
                 f"{len(dst)} in '{opts['new_period']}'.")
        only_src, only_dst, diffs, students = compare_classes(src, dst)
        a, b = opts["filter_period"], opts["new_period"]
        fmt = lambda c: f"{c['name']}, {c['instructor']}  ({c['code']})"
        plural = lambda n: f"{n} student" + ("" if n == 1 else "s")
        self.log("")
        self.log(f"Classes only in {a} ({len(only_src)}):" + ("" if only_src else " none"))
        for c in only_src:
            self.log("  " + fmt(c))
        self.log(f"Classes only in {b} ({len(only_dst)}):" + ("" if only_dst else " none"))
        for c in only_dst:
            self.log("  " + fmt(c))
        self.log(f"Classes in both, but with different details ({len(diffs)}):" + ("" if diffs else " none"))
        for x, _y, notes in diffs:
            self.log(f"  {x['name']}, {x['instructor']}")
            for label, xv, yv in notes:
                self.log(f"      {label}: {a}: {xv or '(blank)'}   |   {b}: {yv or '(blank)'}")
        fewer = sorted([t for t in students if t[3] < t[2]], key=lambda t: t[2] - t[3], reverse=True)
        more = sorted([t for t in students if t[3] > t[2]], key=lambda t: t[3] - t[2], reverse=True)
        for title, rows, word in ((f"Fewer students than in {a}", fewer, "fewer"),
                                  (f"More students than in {a}", more, "more")):
            self.log(f"{title} ({len(rows)} class(es)):" + ("" if rows else " none"))
            if rows and word == "fewer":
                self.log("  (Students = capacity minus open seats. These classes did not get all of "
                         f"their students from {a}.)")
            for x, _y, sx, sy in rows:
                self.log(f"  {x['name']}, {x['instructor']}")
                self.log(f"      {a}: {plural(sx)}   |   {b}: {plural(sy)}   ({abs(sx - sy)} {word})")
        self.log("Compare done.")

    def rollover(self, bot, opts):
        schedule = opts.get("schedule")
        if not schedule and (not opts["first_day"] or not opts["last_day"]):
            self.log(f"Looking up '{opts['new_period']}' on the Terms page...")
            f, l = bot.step("look up the new time period's dates", bot.lookup_term, opts["new_period"])
            opts["first_day"] = opts["first_day"] or f
            opts["last_day"] = opts["last_day"] or l
            self.log(f"  first day {fmt_date(opts['first_day'])}, last day {fmt_date(opts['last_day'])}")
        existing = set()
        if opts["new_period"]:
            self.log(f"Checking what is already in '{opts['new_period']}'...")
            target = dict(opts, filter_period=opts["new_period"])
            self.filter_step(bot, target, quiet=True)
            for c in bot.step("read the new time period's classes", bot.list_classes, ""):
                existing.add((norm_text(c["name"]), norm_text(c["instructor"])))
            self.log(f"  {len(existing)} class(es) already there; those will be skipped.")
        self.filter_step(bot, opts)
        listed = bot.list_classes("" if schedule else opts["name_filter"])
        self.log(f"  read {len(listed)} class(es) from '{opts['filter_period']}'")
        have = lambda c: (norm_text(c["name"]), norm_text(c["instructor"])) in existing
        failed = 0
        jobs = []  # (label, class record, start, end, class code)
        if schedule:
            self.log(f"Matching {len(schedule)} schedule row(s) against {len(listed)} listed class(es)...")
            for entry in schedule:
                label = f"{entry['name']} / {entry['instructor'] or 'any instructor'}"
                hits = match_class(entry, listed)
                if len(hits) == 1 and have(hits[0]):
                    self.log(f"  skip {label}: already in {opts['new_period']}")
                elif len(hits) == 1:
                    jobs.append((label, hits[0], entry["start"], entry["end"], entry["code"]))
                else:
                    failed += 1
                    why = "no class matched" if not hits else f"{len(hits)} classes matched, so it's ambiguous"
                    self.log(f"  FAIL {label}: {why}")
        else:
            jobs = []
            for c in listed:
                if have(c):
                    self.log(f"  skip {c['name']} {c['code']} / {c['instructor']}: already in {opts['new_period']}")
                else:
                    jobs.append((f"{c['name']} {c['code']} / {c['instructor']}", c, None, None, ""))
        if opts["limit"]:
            jobs = jobs[:opts["limit"]]
        self.log(f"{len(jobs)} class(es) to roll over.")
        done = 0
        for i, (label, rec, start, end, code) in enumerate(jobs, 1):
            self.log(f"{i}/{len(jobs)}: {label}")
            try:
                if i > 1:  # the last class left us on its details page: back to the list
                    self.filter_step(bot, opts, quiet=True)
                bot.step("open the class's details page", bot.open_class, rec)
                if opts["dry_run"]:
                    days = bot.step("read class days", bot.read_class_days)
                    s, e = bot.resolve_dates(days, opts, start, end)
                    keep = f"class code {code or opts['code']}" if (code or opts["code"]) else "keeps its class code"
                    self.log(f"  [dry run] days {' '.join(d for d in DAY_ORDER if d in days)}"
                             f" -> would copy with start {fmt_date(s)}, end {fmt_date(e)}, {keep}")
                else:
                    bot.copy_class(opts, start, end, code)
                    self.log("  copied")
                done += 1
            except Exception as ex:
                failed += 1
                self.log(f"  FAIL: {str(ex).splitlines()[0] if str(ex) else type(ex).__name__}")
        label = "Dry run done" if opts["dry_run"] else "Done"
        self.log(f"{label}. {done} ok, {failed} failed.")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ASAP Class Rollover")
        self.geometry("680x640")
        self.cfg = load_config()
        self.cmds, self.logq, self.worker = queue.Queue(), queue.Queue(), None

        form = ttk.LabelFrame(self, text="Rollover settings", padding=8)
        form.pack(fill="x", padx=8, pady=(8, 0))
        self.vars = {}
        fields = [
            ("filter_period", "Roll over FROM time period", "Fall Semester 26-27"),
            ("new_period", "Copy INTO time period", "Spring Semester 2027"),
            ("instructor", "Only this instructor (optional)", ""),
            ("first_day", "New period FIRST day (blank = look up)", ""),
            ("last_day", "New period LAST day (blank = look up)", ""),
            ("skip", "Skip dates, e.g. holidays (optional)", ""),
            ("code", "Class code (blank = keep)", ""),
            ("name_filter", "Only classes containing (optional; commas = any of)", ""),
            ("limit", "Max classes (optional)", ""),
        ]
        for r, (key, label, default) in enumerate(fields):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky="w", pady=2)
            v = tk.StringVar(value=default)
            ttk.Entry(form, textvariable=v, width=34).grid(row=r, column=1, sticky="we", padx=8)
            self.vars[key] = v
        form.columnconfigure(1, weight=1)
        r = len(fields)
        ttk.Label(form, text="Schedule CSV (optional)").grid(row=r, column=0, sticky="w", pady=2)
        sched = ttk.Frame(form)
        sched.grid(row=r, column=1, sticky="we", padx=8)
        self.sched = tk.StringVar()
        ttk.Entry(sched, textvariable=self.sched).pack(side="left", fill="x", expand=True)
        ttk.Button(sched, text="Browse...", command=self.pick_schedule).pack(side="left", padx=(4, 0))
        self.enroll = tk.BooleanVar(value=True)
        self.fixdays = tk.BooleanVar(value=True)
        ttk.Checkbutton(form, text="Copy existing enrollments (rolls students over)",
                        variable=self.enroll).grid(row=len(fields) + 1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Checkbutton(form, text="Fix the dialog's day toggles to match the class's real days",
                        variable=self.fixdays).grid(row=len(fields) + 2, column=0, columnspan=2, sticky="w")

        bar = ttk.Frame(self, padding=(8, 8))
        bar.pack(fill="x")
        ttk.Button(bar, text="1. Open browser", command=self.open_browser).pack(side="left")
        ttk.Button(bar, text="Scan list", command=lambda: self.send("scan")).pack(side="left", padx=6)
        ttk.Button(bar, text="Compare periods", command=lambda: self.send("compare")).pack(side="left")
        ttk.Button(bar, text="Save page snapshot", command=lambda: self.send("snap")).pack(side="left")
        ttk.Button(bar, text="2. Start rollover", command=lambda: self.send("run")).pack(side="left", padx=6)
        self.dry = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Dry run", variable=self.dry).pack(side="left", padx=4)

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

    def pick_schedule(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.sched.set(p)

    def open_browser(self):
        if self.worker and self.worker.is_alive():
            return
        self.worker = Worker(self.cfg, self.log, self.cmds)
        self.worker.start()

    def options(self):
        o = {k: v.get().strip() for k, v in self.vars.items()}
        o["enrollments"] = self.enroll.get()
        o["fix_days"] = self.fixdays.get()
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
        if kind == "run":
            try:
                o["skip"] = parse_skip_dates(o["skip"])
                if self.sched.get().strip():
                    o["schedule"] = read_schedule(self.sched.get().strip())
                    o["first_day"] = o["last_day"] = None
                else:
                    o["schedule"] = None
                    for k in ("first_day", "last_day"):
                        o[k] = parse_date(o[k]) if o[k] else None
                    if o["first_day"] and o["last_day"] and o["first_day"] > o["last_day"]:
                        raise ValueError("first day is after last day")
                    if not (o["first_day"] and o["last_day"]) and not o["new_period"]:
                        raise ValueError("fill in the 'Copy INTO time period' name so the dates can be looked up")
            except (ValueError, OSError) as e:
                return messagebox.showinfo(
                    "Check the settings",
                    f"Problem with the settings or schedule file:\n\n{e}")
            if not o["dry_run"] and not messagebox.askyesno(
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
