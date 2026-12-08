#!/usr/bin/env python3
"""A window for the ASAP enrollments / TOPS goals bot.

Put this file next to your bot script (it loads the script, fills the window with the
script's settings, and runs the script's own code, so the bot itself is not changed).
If your bot script has a different name than asap_bot.py, use the Browse button at the top.

    python asap_bot_gui.py

How to use:
  1. Click "1. Open browser" and log into ASAP.
  2. Check the settings in the tabs (page range, courses, default goals, schedule).
  3. Click "2. Start". "Stop" ends the run after the student it is working on.

Your choices are remembered in asap_bot_gui_settings.json next to this file.
"""

import importlib.util
import json
import re
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import filedialog, messagebox, scrolledtext, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "asap_bot_gui_settings.json")
DEFAULT_BOT = os.path.join(HERE, "asap_bot.py")
PROFILE_DIR = os.path.join(HERE, "chrome_profile_bot")


class StopRun(BaseException):
    """Raised between students when you press Stop. (Not an Exception, so the bot's
    own error handling does not swallow it.)"""


# ---------------------------------------------------------------------------
# Text <-> settings helpers (pure functions)
# ---------------------------------------------------------------------------
def parse_lines(text):
    """One entry per line; blank lines are ignored."""
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def parse_goal_lines(text):
    """'ESL = Improve English skills | Personal goal' lines -> {'ESL': (primary, secondary)}."""
    out = {}
    for ln in parse_lines(text):
        if "=" not in ln:
            raise ValueError(f"'{ln}': write it like  ESL = Improve English skills | Personal goal")
        name, goals = ln.split("=", 1)
        parts = [p.strip() for p in goals.split("|")]
        if len(parts) != 2 or not all(parts) or not name.strip():
            raise ValueError(f"'{ln}': need a name, then '=', then two goals separated by '|'")
        out[name.strip()] = (parts[0], parts[1])
    return out


def goal_lines_text(d):
    return "\n".join(f"{k} = {v[0]} | {v[1]}" for k, v in (d or {}).items())


def parse_pair(text):
    """'Personal goal | Other' -> ('Personal goal', 'Other'); blank -> None."""
    text = (text or "").strip()
    if not text:
        return None
    parts = [p.strip() for p in text.split("|")]
    if len(parts) != 2 or not all(parts):
        raise ValueError(f"'{text}': write two goals separated by '|', or leave it blank")
    return parts[0], parts[1]


def parse_int(text, what, minimum=1, blank=None):
    text = (text or "").strip()
    if not text:
        return blank
    try:
        n = int(text)
    except ValueError:
        raise ValueError(f"{what} must be a whole number")
    if n < minimum:
        raise ValueError(f"{what} must be at least {minimum}")
    return n


def parse_student_ids(text):
    """Student IDs from a pasted list (lines, commas, spaces, or StudentDetail URLs).
    Returns (ids in order without repeats, pieces that were not numbers)."""
    ids, bad, seen = [], [], set()
    for tok in re.split(r"[\s,;]+", text or ""):
        if not tok:
            continue
        m = re.search(r"[?&]id=(\d+)", tok, re.I)
        sid = m.group(1) if m else (tok if tok.isdigit() else None)
        if sid is None:
            bad.append(tok)
        elif sid not in seen:
            seen.add(sid)
            ids.append(sid)
    return ids, bad


def parse_times(text):
    """'08:00, 13:00' -> ['08:00', '13:00'] (checked)."""
    out = []
    for t in [x.strip() for x in (text or "").replace("\n", ",").split(",") if x.strip()]:
        try:
            h, m = t.split(":")
            assert 0 <= int(h) <= 23 and 0 <= int(m) <= 59
        except Exception:
            raise ValueError(f"'{t}' is not a time; use 24-hour HH:MM, like 13:30")
        out.append(f"{int(h):02d}:{int(m):02d}")
    return out


def apply_settings(mod, s):
    """Copy the window's settings onto the bot module's settings (its top-of-file constants)."""
    mod.START_ENROLLMENTS_PAGE = s["start_page"]
    mod.END_ENROLLMENTS_PAGE = s["end_page"]
    mod.TIME_PERIOD_TARGET_TEXT = s["time_period"]
    mod.KEEP_BROWSER_OPEN = s["keep_open"]

    mod.ONLY_PROCESS_COURSES = s["only_courses"]
    mod.ONLY_PROCESS_COURSE_KEYWORDS = s["only_keywords"]
    mod.SKIP_COURSE_NAME_WORDS = s["skip_words"] or [""]
    mod.SKIP_COURSE_NAME_CASE_SENSITIVE = s["case_sensitive"]
    mod.SKIP_PATTERNS = mod._compile_skip_patterns()

    mod.COURSE_KEYWORD_DEFAULT_GOALS = s["keyword_goals"]
    mod.COURSE_EXACT_DEFAULT_GOALS = s["exact_goals"]
    mod.GLOBAL_DEFAULT_GOALS = s["global_goals"]
    mod.ALLOW_SECONDARY_NONE_FALLBACK = s["none_fallback_on"]
    mod.SECONDARY_NONE_FALLBACK = s["none_fallback_goal"]

    mod.ENABLE_SCHEDULING = s["mode"] != "once"
    mod.RUN_INTERVAL_MINUTES = s["interval_minutes"] if s["mode"] == "interval" else None
    mod.INTERVAL_START_TIME = s["window_start"]
    mod.INTERVAL_END_TIME = s["window_end"]
    mod.SCHEDULED_TIMES = s["times"] if s["mode"] == "times" else []
    mod.MAX_RUNS_PER_DAY = s["max_runs"]


def load_bot_module(path):
    spec = importlib.util.spec_from_file_location("asap_bot_script", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["asap_bot_script"] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# The worker: owns the browser and runs the bot's own functions
# ---------------------------------------------------------------------------
class Worker(threading.Thread):
    def __init__(self, path, log, status, cmds, stop):
        super().__init__(daemon=True)
        self.path, self.log, self.status, self.cmds, self.stop = path, log, status, cmds, stop
        self.mod = None
        self.ready = False  # logged in and on the right page

    # --- stop-aware helpers
    def check_stop(self):
        if self.stop.is_set():
            raise StopRun()

    def nap(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.check_stop()
            time.sleep(min(1, max(0.0, end - time.time())))

    # --- set up the module so its output comes to the window and Stop works
    def hook(self, mod):
        orig_log = mod.log

        def log(msg):
            orig_log(msg)  # still prints and writes the bot's own log file
            self.log(str(msg))
        mod.log = log

        def print_status(stats, page, card_pos, card_total, last_status):
            self.status(f"Run #{mod.CURRENT_RUN_NUMBER}  page {page}  card {card_pos}/{card_total}  |  "
                        f"changed {stats['processed']}  already right {stats['verified']}  "
                        f"skipped {stats['skipped_cards_course_filter'] + stats['skipped_students_missing_goals'] + stats['skipped_repeat_student']}  "
                        f"errors {stats['failed_cards']}  |  {mod._elapsed_hms()}")
        mod.print_status = print_status

        orig_card = mod.process_one_card

        def process_one_card(*a, **k):
            self.check_stop()
            return orig_card(*a, **k)
        mod.process_one_card = process_one_card

        # Student page: make sure the status filter says "All Enrollments" (ASAP often
        # shows "All Active Statuses"), before each pass and again after the
        # "Show Historical Enrollments" box is toggled.
        orig_student = mod.process_student_current_then_historical

        def process_student(*a, **k):
            self.ensure_all_enrollments()
            return orig_student(*a, **k)
        mod.process_student_current_then_historical = process_student

        orig_hist = mod._try_set_historical_checkbox

        def try_set_historical(enabled):
            r = orig_hist(enabled)
            self.ensure_all_enrollments()
            return r
        mod._try_set_historical_checkbox = try_set_historical

    def ensure_all_enrollments(self, want="All Enrollments"):
        mod = self.mod
        By, driver = mod.By, mod.driver
        try:
            box = driver.find_elements(By.XPATH, "//span[@aria-owns='ddStatus_listbox']")
            if not box:
                return
            box = box[0]
            shown = (box.find_element(By.CSS_SELECTOR, "span.k-input").text or "").strip()
            if shown == want:
                return
            self.log(f"Status filter says '{shown}'; changing it to '{want}'...")
            for _ in range(3):
                driver.execute_script("arguments[0].scrollIntoView({block:'center'});", box)
                driver.execute_script("arguments[0].click();", box)
                end = time.time() + 5
                item = None
                while time.time() < end and item is None:
                    for li in driver.find_elements(By.CSS_SELECTOR, "#ddStatus_listbox li"):
                        if (li.get_attribute("textContent") or "").strip() == want:
                            item = li
                            break
                    time.sleep(0.2)
                if item is not None:
                    driver.execute_script("arguments[0].click();", item)
                    t0 = time.time()
                    while time.time() - t0 < 8:
                        now = (box.find_element(By.CSS_SELECTOR, "span.k-input").text or "").strip()
                        if now == want:
                            mod._wait_student_grid_settled(timeout=25, grace_after_mask_gone=2.0)
                            self.log(f"Status filter is now '{want}'.")
                            return
                        time.sleep(0.2)
            self.log(f"WARNING: could not set the status filter to '{want}'.")
        except StopRun:
            raise
        except Exception as e:
            self.log(f"WARNING: status filter step failed ({type(e).__name__}); carrying on.")

    def run(self):
        while True:
            cmd = self.cmds.get()
            if cmd[0] == "quit":
                break
            try:
                if cmd[0] == "open":
                    self.open_browser(cmd[1])
                elif cmd[0] == "run":
                    self.run_job(cmd[1])
                elif cmd[0] == "fix":
                    self.fix_students(cmd[1])
            except StopRun:
                self.log("Stopped.")
            except Exception as e:
                self.log(f"ERROR: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
            finally:
                self.stop.clear()
                self.status("")
        try:
            if self.mod and self.mod.driver and not self.mod.KEEP_BROWSER_OPEN:
                self.mod.driver.quit()
        except Exception:
            pass

    # --- commands
    def open_browser(self, s):
        if self.mod is None:
            self.mod = load_bot_module(self.path)
            self.hook(self.mod)
        mod = self.mod
        apply_settings(mod, s)
        if mod.driver is not None:
            self.log("The browser is already open.")
            return
        if s["remember_login"]:
            mod.chrome_options.add_argument(f"--user-data-dir={PROFILE_DIR}")
        try:
            from selenium import webdriver  # noqa: F401  (the bot module already needs it)
            mod.driver = mod.webdriver.Chrome(options=mod.chrome_options)
        except Exception as e:
            mod.driver = None
            raise RuntimeError("Could not start Chrome. If a window from this tool is still open, "
                               f"close it and try again. ({str(e).splitlines()[0] if str(e) else type(e).__name__})")
        mod.wait = mod.WebDriverWait(mod.driver, 25)
        mod.driver.get(mod.HOME_URL)
        self.log("Browser open. Log into ASAP now, then click '2. Start'.")

    def login_and_prepare(self):
        mod = self.mod
        if self.ready:
            return
        self.log("Checking that you are logged in...")
        if not mod.is_session_valid():
            mod.driver.get(mod.HOME_URL)
            self.log("Not logged in yet. Log into ASAP in the browser window; the run continues by itself.")
            t0 = time.time()
            while time.time() - t0 < 30 * 60:
                self.check_stop()
                try:
                    if "admin.asapconnected.com/home" in mod.driver.current_url.lower():
                        break
                except Exception:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Timed out waiting for the login (30 minutes).")
            try:
                mod.wait.until(mod.EC.element_to_be_clickable((mod.By.LINK_TEXT, "Return to ASAP Classic"))).click()
            except Exception:
                pass
            time.sleep(1)
            mod.ensure_time_period_all_time_periods(timeout=25, on_enrollments_page=False)
        self.ready = True

    def fix_students(self, s):
        """Visit each listed student directly and enter/verify their goals on every enrollment."""
        if self.mod is None or self.mod.driver is None:
            raise RuntimeError("Click '1. Open browser' first.")
        mod = self.mod
        apply_settings(mod, s)
        self.login_and_prepare()
        ids = s["fix_ids"]
        stats = {"processed": 0, "verified": 0, "failed_cards": 0, "new_unique_students_visited": 0,
                 "skipped_students_missing_goals": 0, "skipped_cards_course_filter": 0,
                 "skipped_repeat_student": 0}
        old_verify = mod.VERIFY_PROCESSED
        mod.VERIFY_PROCESSED = True  # re-check even enrollments logged as done before
        rows = mod.load_processed_rows()
        keys = set(rows.keys())
        done, problems = 0, []
        self.log(f"Fixing goals for {len(ids)} student(s).")
        try:
            for n, sid in enumerate(ids, 1):
                self.check_stop()
                self.status(f"Fix list: student {n}/{len(ids)} ({sid})  |  changed {stats['processed']}  "
                            f"already right {stats['verified']}  errors {stats['failed_cards']}")
                self.log(f"\n===== Fix list {n}/{len(ids)}: student {sid} =====")
                before = stats["failed_cards"]
                try:
                    mod.driver.get(f"https://app.asapconnected.com/StudentDetail.aspx?id={sid}")
                    mod.wait.until(mod.EC.presence_of_element_located((mod.By.TAG_NAME, "body")))
                    mod._wait_student_grid_present(timeout=25)
                    shown, g1, g2, _p, _s = mod._read_student_id_and_goals_from_student_detail(course_name="")
                    if shown and shown != sid:
                        self.log(f"Note: the page says ASAP Student ID {shown}, but you listed {sid}.")
                    if not g1 or not g2:
                        stats["skipped_students_missing_goals"] += 1
                        problems.append(f"{sid}: no goals could be worked out (set them on the student, or add a default goal)")
                        continue
                    mod.process_student_current_then_historical(
                        student_id=shown or sid, goal1=g1, goal2=g2, processed_keys=keys, rows_by_key=rows,
                        enrollments_list_page="", card_details={"course_name_card": "(fix list)",
                                                                "course_code_card": "", "enrollment_date_card": ""},
                        card_index="", stats=stats)
                    if stats["failed_cards"] > before:
                        problems.append(f"{sid}: some enrollments failed (see the log)")
                    else:
                        done += 1
                except StopRun:
                    raise
                except Exception as e:
                    stats["failed_cards"] += 1
                    mod.log_exception(f"Fix list student {sid}", e)
                    problems.append(f"{sid}: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
        finally:
            mod.VERIFY_PROCESSED = old_verify
        self.log(f"\nFix list finished: {done} of {len(ids)} student(s) went through cleanly. "
                 f"Changed {stats['processed']}, already right {stats['verified']}, errors {stats['failed_cards']}.")
        for line in problems:
            self.log(f"  needs a look: {line}")

    def run_job(self, s):
        if self.mod is None or self.mod.driver is None:
            raise RuntimeError("Click '1. Open browser' first.")
        mod = self.mod
        apply_settings(mod, s)
        self.login_and_prepare()

        mode = s["mode"]
        use_interval = mode == "interval" and bool(mod.RUN_INTERVAL_MINUTES)
        times = mod.parse_scheduled_times(mod.SCHEDULED_TIMES) if mode == "times" else []
        if mode == "times" and not times:
            self.log("No valid times were given, so this will run once.")
        start = mod.parse_time_string(mod.INTERVAL_START_TIME) if use_interval else None
        end = mod.parse_time_string(mod.INTERVAL_END_TIME) if use_interval else None
        repeating = use_interval or bool(times)
        if mod.MAX_RUNS_PER_DAY:
            self.log(f"Maximum runs per day: {mod.MAX_RUNS_PER_DAY}")

        totals = {"runs": 0, "processed": 0, "verified": 0, "failed": 0}
        self.nap(mod.INITIAL_RUN_DELAY_SECONDS)
        while True:
            try:
                rows = mod.load_processed_rows()
                st = mod.run_single_pass(rows, set(rows.keys()))
                totals["runs"] += 1
                totals["processed"] += st["processed"]
                totals["verified"] += st["verified"]
                totals["failed"] += st["failed_cards"]
                mod.increment_daily_run_count()
                self.log(f"Totals after {totals['runs']} run(s): changed {totals['processed']}, "
                         f"already right {totals['verified']}, errors {totals['failed']}, "
                         f"runs today {mod.RUNS_TODAY}")
            except StopRun:
                raise
            except Exception as e:
                mod.log_exception("run_single_pass", e)
                self.log("The run hit an error. It will try again at the next scheduled run, if there is one.")

            if not repeating:
                break
            if not mod.check_daily_run_limit():
                self.log(f"Daily run limit ({mod.MAX_RUNS_PER_DAY}) reached.")
                if times:
                    h, m = times[0]
                    nxt = datetime.combine(datetime.now().date() + timedelta(days=1),
                                           datetime.min.time().replace(hour=h, minute=m))
                else:
                    nxt = mod.get_next_interval_window_start(start)
            elif use_interval:
                nxt = mod.get_next_interval_time(mod.RUN_INTERVAL_MINUTES, start, end)
            else:
                nxt = mod.get_next_scheduled_time(times)
            if nxt is None:
                break
            secs = max(0.0, (nxt - datetime.now()).total_seconds())
            self.log(f"Next run: {nxt.strftime('%Y-%m-%d %H:%M')} (in {mod.format_wait_time(secs)}). "
                     "Press Stop to cancel.")
            self.nap(secs)
        self.log("Done. " + (f"{totals['runs']} run(s): changed {totals['processed']}, "
                              f"already right {totals['verified']}, errors {totals['failed']}."
                              if totals["runs"] else ""))


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ASAP enrollments / TOPS goals bot")
        self.geometry("760x760")
        self.logq, self.statq = queue.Queue(), queue.Queue()
        self.cmds, self.stop = queue.Queue(), threading.Event()
        self.worker = None
        self.saved = self.load_saved()
        self.mod = None

        top = ttk.Frame(self, padding=(8, 8, 8, 0))
        top.pack(fill="x")
        ttk.Label(top, text="Bot script:").pack(side="left")
        self.bot_path = tk.StringVar(value=self.saved.get("bot_path") or DEFAULT_BOT)
        ttk.Entry(top, textvariable=self.bot_path).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(top, text="Browse...", command=self.browse).pack(side="left")

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="x", padx=8, pady=8)
        self.v = {}
        self.t = {}
        self.build_run_tab()
        self.build_courses_tab()
        self.build_goals_tab()
        self.build_schedule_tab()
        self.build_fix_tab()

        bar = ttk.Frame(self, padding=(8, 0))
        bar.pack(fill="x")
        ttk.Button(bar, text="1. Open browser", command=self.open_browser).pack(side="left")
        ttk.Button(bar, text="2. Start", command=self.start).pack(side="left", padx=6)
        ttk.Button(bar, text="3. Fix listed students", command=self.fix_list).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Stop", command=self.do_stop).pack(side="left")
        ttk.Button(bar, text="Open log file", command=lambda: self.open_file("log")).pack(side="left", padx=(18, 4))
        ttk.Button(bar, text="Open processed.csv", command=lambda: self.open_file("processed")).pack(side="left")

        self.status = tk.StringVar()
        ttk.Label(self, textvariable=self.status, foreground="#036", padding=(8, 6, 8, 0)).pack(fill="x")
        self.out = scrolledtext.ScrolledText(self, state="disabled", height=14)
        self.out.pack(fill="both", expand=True, padx=8, pady=8)
        self.after(150, self.drain)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.load_defaults_from_module(quiet=True)

    # --- building the tabs
    def entry(self, parent, row, key, label, width=14, hint=""):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        self.v[key] = tk.StringVar(value=self.saved.get(key, ""))
        ttk.Entry(parent, textvariable=self.v[key], width=width).grid(row=row, column=1, sticky="w", padx=6)
        if hint:
            ttk.Label(parent, text=hint, foreground="#666").grid(row=row, column=2, sticky="w")

    def check(self, parent, row, key, text, default):
        self.v[key] = tk.BooleanVar(value=self.saved.get(key, default))
        ttk.Checkbutton(parent, text=text, variable=self.v[key]).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=2)

    def box(self, parent, row, key, label, height=4, hint=""):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="nw", pady=(6, 0))
        txt = tk.Text(parent, height=height, width=52, wrap="none")
        txt.grid(row=row, column=1, columnspan=2, sticky="we", padx=6, pady=(6, 0))
        txt.insert("1.0", self.saved.get(key, ""))
        self.t[key] = txt
        if hint:
            ttk.Label(parent, text=hint, foreground="#666").grid(row=row + 1, column=1, columnspan=2, sticky="w", padx=6)

    def build_run_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Pages")
        self.entry(f, 0, "start_page", "Start on enrollments page:", 6, "e.g. 1  (1 = the newest enrollments)")
        self.entry(f, 1, "end_page", "Stop after page:", 6, "e.g. 20  (blank = keep going until the last page)")
        self.entry(f, 2, "time_period", "Time period to show:", 24, "e.g. All Time Periods, or Spring Semester 2027 (as written in ASAP's list)")
        self.check(f, 3, "keep_open", "Leave the browser open when finished", True)
        self.check(f, 4, "remember_login", "Remember my login (uses its own Chrome profile folder)", False)

    def build_courses_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Courses")
        ttk.Label(f, text="If either of the first two boxes has anything in it, ONLY those courses are processed "
                          "and the skip list is ignored.", foreground="#666", wraplength=640).grid(
            row=0, column=0, columnspan=3, sticky="w")
        self.box(f, 1, "only_courses", "Only these courses\n(exact names, one per line):", 4,
                 "e.g.  ESL Beginning Literacy A    (one full course name per line)")
        self.box(f, 3, "only_keywords", "Only courses containing\nthese words (one per line):", 3,
                 "e.g.  Citizenship    (matches any course with that word in its name)")
        self.box(f, 5, "skip_words", "Skip courses containing\nthese words (one per line):", 3,
                 "e.g.  Orientation    (leave blank to skip nothing)")
        self.check(f, 7, "case_sensitive", "Skip list is case-sensitive", True)

    def build_goals_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Default goals")
        ttk.Label(f, text="Used when a student's goals are blank or not recognized. One line each, like:  "
                          "ESL = Improve English skills | Personal goal", foreground="#666",
                  wraplength=640).grid(row=0, column=0, columnspan=3, sticky="w")
        self.box(f, 1, "keyword_goals", "Course CONTAINS the word:", 5,
                 "e.g.  ESL = Improve English skills | Personal goal")
        self.box(f, 3, "exact_goals", "Course name is EXACTLY:", 3,
                 "e.g.  GED Math = Earn a GED | Get a better job")
        self.entry(f, 5, "global_goals", "Anything else:", 36, "e.g. Improve English skills | Personal goal   (blank = skip these students)")
        self.check(f, 6, "none_fallback_on", "When ASAP shows 'N - None' as the secondary goal, use:", False)
        self.entry(f, 7, "none_fallback_goal", "   that secondary goal:", 24, "e.g. Personal goal")

    def build_fix_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Fix list")
        ttk.Label(f, text="Student IDs to fix (one per line, or separated by commas/spaces).\n"
                          "Example:\n14654106\n14654107\n14654110\n(or paste StudentDetail links).", justify="left").grid(row=0, column=0, sticky="w")
        txt = tk.Text(f, height=10, width=40, wrap="word")
        txt.grid(row=1, column=0, sticky="we", pady=6)
        txt.insert("1.0", self.saved.get("fix_ids", ""))
        self.t["fix_ids"] = txt
        ttk.Label(f, text="Then click '3. Fix listed students'. Each student's own page is opened directly, so the\n"
                          "enrollment pages are skipped. Goals come from the student's page, like a normal run.",
                  foreground="#666", justify="left").grid(row=2, column=0, sticky="w")

    def build_schedule_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Schedule")
        self.v["mode"] = tk.StringVar(value=self.saved.get("mode", "once"))
        for i, (val, text) in enumerate((("once", "Run once, then stop"),
                                         ("interval", "Repeat every N minutes"),
                                         ("times", "Run at set times each day"))):
            ttk.Radiobutton(f, text=text, value=val, variable=self.v["mode"]).grid(
                row=i, column=0, columnspan=3, sticky="w")
        self.entry(f, 3, "interval_minutes", "   Every (minutes):", 6, "e.g. 60")
        self.entry(f, 4, "window_start", "   Don't start before:", 8, "e.g. 06:00  (24-hour; blank = any time)")
        self.entry(f, 5, "window_end", "   Don't start after:", 8, "e.g. 23:59  (24-hour; blank = any time)")
        self.entry(f, 6, "times", "   At these times:", 24, "e.g. 08:00, 13:00, 23:00  (24-hour, separated by commas)")
        self.entry(f, 7, "max_runs", "Most runs per day:", 6, "e.g. 3  (blank = no limit)")

    # --- settings in/out
    def load_saved(self):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}

    def collect(self):
        """Read the window into the settings dict the worker uses (raises ValueError if wrong)."""
        g = lambda k: self.v[k].get().strip() if isinstance(self.v[k], tk.StringVar) else self.v[k].get()
        tx = lambda k: self.t[k].get("1.0", "end")
        start = parse_int(g("start_page"), "Start page", 1, blank=1)
        end = parse_int(g("end_page"), "Stop-after page", 1, blank=None)
        if end is not None and end < start:
            raise ValueError("'Stop after page' is before 'Start on page'")
        mode = g("mode")
        interval = parse_int(g("interval_minutes"), "Minutes between runs", 1, blank=None)
        if mode == "interval" and not interval:
            raise ValueError("Fill in how many minutes to wait between runs")
        times = parse_times(g("times"))
        if mode == "times" and not times:
            raise ValueError("Fill in at least one time to run at")
        for k in ("window_start", "window_end"):
            if g(k):
                parse_times(g(k))
        if g("none_fallback_on") and not g("none_fallback_goal"):
            raise ValueError("Fill in the secondary goal to use when ASAP shows 'N - None'")
        fix_ids, fix_bad = parse_student_ids(tx("fix_ids"))
        return {
            "fix_ids": fix_ids, "fix_bad": fix_bad,
            "start_page": start, "end_page": end,
            "time_period": g("time_period") or "All Time Periods",
            "keep_open": g("keep_open"), "remember_login": g("remember_login"),
            "only_courses": parse_lines(tx("only_courses")),
            "only_keywords": parse_lines(tx("only_keywords")),
            "skip_words": parse_lines(tx("skip_words")),
            "case_sensitive": g("case_sensitive"),
            "keyword_goals": parse_goal_lines(tx("keyword_goals")),
            "exact_goals": parse_goal_lines(tx("exact_goals")),
            "global_goals": parse_pair(g("global_goals")),
            "none_fallback_on": g("none_fallback_on"), "none_fallback_goal": g("none_fallback_goal"),
            "mode": mode, "interval_minutes": interval,
            "window_start": g("window_start"), "window_end": g("window_end"),
            "times": times, "max_runs": parse_int(g("max_runs"), "Most runs per day", 1, blank=None),
        }

    def save(self):
        data = {k: (v.get() if isinstance(v, (tk.StringVar, tk.BooleanVar)) else v) for k, v in self.v.items()}
        data.update({k: t.get("1.0", "end").strip() for k, t in self.t.items()})
        data["bot_path"] = self.bot_path.get()
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            pass

    def load_defaults_from_module(self, quiet=False):
        """First time (nothing saved), fill the window from the bot script's own settings."""
        if self.saved.get("start_page") is not None:
            return
        path = self.bot_path.get()
        if not os.path.exists(path):
            if not quiet:
                messagebox.showinfo("Bot script", f"Could not find the bot script:\n{path}")
            return
        try:
            m = load_bot_module(path)
        except Exception as e:
            self.log(f"Could not read the bot script: {e}")
            return
        s = lambda k, val: self.v[k].set(val)
        s("start_page", str(m.START_ENROLLMENTS_PAGE or "1"))
        s("end_page", "" if m.END_ENROLLMENTS_PAGE is None else str(m.END_ENROLLMENTS_PAGE))
        s("time_period", m.TIME_PERIOD_TARGET_TEXT)
        s("keep_open", bool(m.KEEP_BROWSER_OPEN))
        s("case_sensitive", bool(m.SKIP_COURSE_NAME_CASE_SENSITIVE))
        s("none_fallback_on", bool(m.ALLOW_SECONDARY_NONE_FALLBACK))
        s("none_fallback_goal", m.SECONDARY_NONE_FALLBACK)
        s("global_goals", " | ".join(m.GLOBAL_DEFAULT_GOALS) if m.GLOBAL_DEFAULT_GOALS else "")
        s("mode", "once" if not m.ENABLE_SCHEDULING else
          ("times" if m.SCHEDULED_TIMES else "interval"))
        s("interval_minutes", str(m.RUN_INTERVAL_MINUTES or ""))
        s("window_start", m.INTERVAL_START_TIME or "")
        s("window_end", m.INTERVAL_END_TIME or "")
        s("times", ", ".join(m.SCHEDULED_TIMES or []))
        s("max_runs", "" if m.MAX_RUNS_PER_DAY is None else str(m.MAX_RUNS_PER_DAY))
        put = lambda k, text: (self.t[k].delete("1.0", "end"), self.t[k].insert("1.0", text))
        put("only_courses", "\n".join(m.ONLY_PROCESS_COURSES or []))
        put("only_keywords", "\n".join(m.ONLY_PROCESS_COURSE_KEYWORDS or []))
        put("skip_words", "\n".join(w for w in (m.SKIP_COURSE_NAME_WORDS or []) if w.strip()))
        put("keyword_goals", goal_lines_text(m.COURSE_KEYWORD_DEFAULT_GOALS))
        put("exact_goals", goal_lines_text(m.COURSE_EXACT_DEFAULT_GOALS))

    # --- actions
    def browse(self):
        p = filedialog.askopenfilename(filetypes=[("Python", "*.py")])
        if p:
            self.bot_path.set(p)
            self.saved.pop("start_page", None)  # reload settings from this script
            self.load_defaults_from_module()

    def log(self, msg):
        self.logq.put(msg)

    def drain(self):
        while not self.logq.empty():
            self.out.config(state="normal")
            self.out.insert("end", self.logq.get() + "\n")
            self.out.see("end")
            self.out.config(state="disabled")
        last = None
        while not self.statq.empty():
            last = self.statq.get()
        if last is not None:
            self.status.set(last)
        self.after(150, self.drain)

    def ensure_worker(self):
        path = self.bot_path.get()
        if not os.path.exists(path):
            messagebox.showinfo("Bot script", f"Could not find the bot script:\n{path}\n\nUse Browse... to pick it.")
            return False
        if not (self.worker and self.worker.is_alive()):
            self.worker = Worker(path, self.log, self.statq.put, self.cmds, self.stop)
            self.worker.start()
        return True

    def send(self, kind):
        try:
            s = self.collect()
        except ValueError as e:
            messagebox.showinfo("Check the settings", str(e))
            return
        if not self.ensure_worker():
            return
        self.save()
        self.cmds.put((kind, s))

    def open_browser(self):
        self.send("open")

    def fix_list(self):
        try:
            s = self.collect()
        except ValueError as e:
            messagebox.showinfo("Check the settings", str(e))
            return
        if not s["fix_ids"]:
            messagebox.showinfo("Fix list", "Put at least one student ID on the 'Fix list' tab first.")
            return
        if s["fix_bad"] and not messagebox.askokcancel(
                "Fix list", "These are not student IDs and will be ignored:\n\n" + ", ".join(s["fix_bad"][:10])
                + "\n\nContinue with the other " + str(len(s["fix_ids"])) + "?"):
            return
        if not self.ensure_worker():
            return
        self.save()
        self.cmds.put(("fix", s))

    def start(self):
        self.send("run")

    def do_stop(self):
        self.stop.set()
        self.log("Stopping after the student it is on...")

    def open_file(self, which):
        mod = self.worker.mod if self.worker and self.worker.mod else None
        name = (getattr(mod, "LOG_FILE", "asap_bot_log.txt") if which == "log"
                else getattr(mod, "PROCESSED_FILE", "processed.csv"))
        path = os.path.abspath(name)
        if not os.path.exists(path):
            return messagebox.showinfo("Not there yet", f"{name} has not been created yet.")
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            messagebox.showinfo("Could not open", str(e))

    def close(self):
        self.save()
        self.stop.set()
        self.cmds.put(("quit",))
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
