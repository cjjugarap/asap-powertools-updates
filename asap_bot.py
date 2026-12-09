#!/usr/bin/env python3
"""ASAP enrollments / TOPS goals bot, with a window to run it. One file, nothing else needed.

    python asap_bot.py

How to use:
  1. Click "1. Open browser" and log into ASAP.
  2. Check the settings in the tabs (page range, courses, default goals, schedule).
  3. Click "2. Start" for a normal run through the enrollment pages, or put student IDs on the
     "Fix list" tab and click "3. Fix listed students". "Stop" ends after the current student.

Your choices are remembered in asap_bot_gui_settings.json next to this file.

The file has two parts: PART 1 is the bot itself (its settings, ASAP steps and logging),
PART 2 is the window and the worker that drives it.
"""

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
from tkinter import messagebox, scrolledtext, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "asap_bot_gui_settings.json")
PROFILE_DIR = os.path.join(HERE, "chrome_profile_bot")




# ===========================================================================
# PART 1: THE BOT
# ===========================================================================
import csv
import os
import re
import time
import traceback
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qs
import threading

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    StaleElementReferenceException,
    ElementClickInterceptedException,
)

# =========================
# SCHEDULING CONFIG
# =========================
# Choose ONE scheduling mode by setting the other to None/empty

# Option 1: Run every X minutes (set to None or 0 to disable)
RUN_INTERVAL_MINUTES = None  # e.g., 60 for every hour, None to disable

# Interval mode time boundaries (24-hour format "HH:MM")
# Only applies when using RUN_INTERVAL_MINUTES
# Set both to None or "" to run 24/7
INTERVAL_START_TIME = "06:00"  # e.g., "06:00" - don't start runs before this time
INTERVAL_END_TIME = "23:59"    # e.g., "23:59" - don't start runs after this time

# Option 2: Run at specific times daily (24-hour format "HH:MM")
# Set to empty list [] or None to disable
SCHEDULED_TIMES = []  # e.g., ["08:00", "13:00", "23:00"] for 8am, 1pm, 11pm

# MODE SWITCH:
#   ENABLE_SCHEDULING = False -> run once and exit (default)
#   ENABLE_SCHEDULING = True  -> repeat using RUN_INTERVAL_MINUTES or SCHEDULED_TIMES
#                                (if both are set, SCHEDULED_TIMES wins)
ENABLE_SCHEDULING = False

# Maximum number of runs per day (safety limit, set to None for unlimited)
MAX_RUNS_PER_DAY = 3

# How long to wait (seconds) before the first scheduled run after login
INITIAL_RUN_DELAY_SECONDS = 1

# Keep browser open between runs (recommended for scheduled runs)
KEEP_BROWSER_OPEN = True

# =========================
# CONFIG
# =========================
HOME_URL = "https://app.asapconnected.com/default.aspx"
ENROLLMENTS_URL = "https://app.asapconnected.com/Enrollments.aspx"

LOG_FILE = "asap_bot_log.txt"
PROCESSED_FILE = "processed.csv"

VERIFY_PROCESSED = True  # keep; still useful for logic flow

# Choose where to start/end on Enrollments.aspx
# Typical: 1-3 for routine runs on newest enrollments; a high start page for backfills
START_ENROLLMENTS_PAGE = 1
END_ENROLLMENTS_PAGE = 20  # inclusive, e.g. 25; or None for "until last"

# Time Period dropdown config
TIME_PERIOD_SELECT_ID = "ddlTimePeriod"
TIME_PERIOD_TARGET_TEXT = "All Time Periods"

# Course-name skip filter (whole-word match) - BLOCKLIST
SKIP_COURSE_NAME_WORDS = [""]  # e.g. ["ESL", "GED"]
SKIP_COURSE_NAME_CASE_SENSITIVE = True  # False = case-insensitive

# Course-name ALLOWLIST - only process these courses, skip everything else
# Set to [] or None to disable (process all courses, subject to blocklist above)
ONLY_PROCESS_COURSES = []  # e.g. ["ESL Beginning Level 1", "GED Prep Morning"] - exact match
ONLY_PROCESS_COURSE_KEYWORDS = []  # e.g. ["ESL", "Citizenship", "Conversational English", "GED"] - keyword match

# Secondary-goal fallback when ASAP shows "N - None"
ALLOW_SECONDARY_NONE_FALLBACK = False
SECONDARY_NONE_FALLBACK = "Other"  # must exist in TOPS Goal dropdown

# Recovery / broken-page handling
PREFER_FAST_BACK_RECOVERY = True
FAST_BACK_MAX_STEPS = 6
ENROLLMENTS_BROKEN_MAX_RETRIES = 3  # if we detect the "blank enrollments bug" repeatedly

GOAL_MAPPING = {
    "IBS - Improve basic skills": "Improve basic literacy skills",
    "IES - Improve English skills": "Improve English skills",
    "HS - H.S. Dipl./HSE": "H.S. Diploma/HSE",
    "GJ - Get a job": "Get a job",
    "RJ - Retain job": "Retain a job",
    "ECT - Enter college or training": "Enter college or training",
    "WBP - Work-based project": "Work-based project",
    "FG - Family Goal": "Family goal",
    "CIT - U.S. Citizenship": "U.S. Citizenship",
    "MIL - Military": "Military",
    "PG - Personal Goal": "Personal goal",
    "O - Other Attainable Goal": "Other",
    "GBJ - Get a better job": "Get a better job",
    "ESTT - Enter Short Term Training": "Enter short-term training",
    "GOT - Get off TANF or other Public Assistance": "Get off TANF or other Public Assistance",
    # Some sites show this explicitly; we treat it as "no secondary"
    "N - None": None,
}

# =========================
# DEFAULT GOALS CONFIG
# =========================
# Used when student's Primary or Secondary Goal is missing/blank/unrecognized
# Goals must match TOPS dropdown values exactly

# Priority 1: Exact course name match
# Set to {} or None to disable
COURSE_EXACT_DEFAULT_GOALS = {
    # "ESL Beginning Level 1": ("Improve English skills", "Personal goal"),
    # "GED Prep Morning": ("H.S. Diploma/HSE", "Get a job"),
}

# Priority 2: Keyword match (if course name contains this word)
# Set to {} or None to disable
COURSE_KEYWORD_DEFAULT_GOALS = {
    "ESL": ("Improve English skills", "Personal goal"),
    "Citizenship": ("Improve English skills", "Personal goal"),
    "Conversational English": ("Improve English skills", "Personal goal"),
    "GED": ("H.S. Diploma/HSE", "Personal goal"),
    # "Family Literacy": ("Improve English skills", "Get a job"),
    # "IET Support": ("Improve English skills", "Get a job"),
}

# Priority 3: Global fallback (used if no exact or keyword match)
# Set to None to skip students with no match (current behavior)
GLOBAL_DEFAULT_GOALS = None  # e.g., ("Personal goal", "Other")

# =========================
# SELENIUM SETUP
# =========================
chrome_options = webdriver.ChromeOptions()
chrome_options.add_experimental_option("detach", True)
driver = None  # Will be initialized in main()
wait = None

# =========================
# LOGGING / UTILS
# =========================
RUN_STARTED_AT = time.time()
CURRENT_RUN_NUMBER = 0
RUNS_TODAY = 0
LAST_RUN_DATE = None
ALL_UNIQUE_STUDENTS_VISITED = set()  # Tracks distinct students whose detail page was opened across all runs


def _ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ts_12h() -> str:
    # e.g. 01/07/2026 02:15:04 PM
    return datetime.now().strftime("%m/%d/%Y %I:%M:%S %p")


def log(msg: str):
    line = f"[{_ts()}] {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def screenshot(tag: str):
    try:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", tag)[:60]
        name = f"shot_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe}.png"
        driver.save_screenshot(name)
        log(f"📸 Screenshot saved: {name}")
    except Exception as e:
        log(f"⚠️ Screenshot failed: {repr(e)}")


def log_exception(step_name: str, exc: Exception):
    log(f"❌ FAILED at step: {step_name}")
    try:
        log(f"URL: {driver.current_url}")
        log(f"TITLE: {driver.title}")
    except Exception:
        pass
    log(f"EXCEPTION: {repr(exc)}")
    tb = traceback.format_exc()
    log("TRACEBACK:")
    for ln in tb.splitlines():
        log("  " + ln)
    screenshot(step_name)


def normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def get_inner_text(el) -> str:
    try:
        return driver.execute_script("return arguments[0].innerText || arguments[0].textContent || '';", el) or ""
    except Exception:
        try:
            return el.text or ""
        except Exception:
            return ""


def safe_click(el, label="element", retries=3):
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
            time.sleep(0.05)
            try:
                el.click()
            except (ElementClickInterceptedException, StaleElementReferenceException):
                driver.execute_script("arguments[0].click();", el)
            return
        except (StaleElementReferenceException, ElementClickInterceptedException) as e:
            last_exc = e
            log(f"⚠️ safe_click retry {attempt}/{retries} for {label}: {repr(e)}")
            time.sleep(0.25)
    if last_exc:
        raise last_exc


def safe_send_keys(el, text: str, label="input", retries=3, clear=True):
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
            time.sleep(0.05)
            el.click()
            time.sleep(0.05)
            if clear:
                try:
                    el.clear()
                except Exception:
                    el.send_keys(Keys.CONTROL, "a")
                    el.send_keys(Keys.BACKSPACE)
            el.send_keys(text)
            return
        except (StaleElementReferenceException, ElementClickInterceptedException) as e:
            last_exc = e
            log(f"⚠️ safe_send_keys retry {attempt}/{retries} for {label}: {repr(e)}")
            time.sleep(0.25)
    if last_exc:
        raise last_exc


def _is_checked_checkbox(cb) -> bool:
    try:
        return bool(driver.execute_script("return !!arguments[0].checked;", cb))
    except Exception:
        try:
            return bool(cb.is_selected())
        except Exception:
            return False


def _open_in_new_tab(url: str, timeout=12) -> str:
    """Open URL in new tab, switch to it, return original handle."""
    original = driver.current_window_handle
    existing = set(driver.window_handles)
    driver.execute_script("window.open(arguments[0], '_blank');", url)

    t0 = time.time()
    new_handle = None
    while time.time() - t0 < timeout:
        diff = list(set(driver.window_handles) - existing)
        if diff:
            new_handle = diff[0]
            break
        time.sleep(0.1)

    if not new_handle:
        raise RuntimeError(f"Failed to open new tab: {url}")

    driver.switch_to.window(new_handle)
    wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
    return original


def _close_current_tab_and_return(original_handle: str):
    try:
        driver.close()
    except Exception:
        pass
    driver.switch_to.window(original_handle)


def _elapsed_hms() -> str:
    sec = int(time.time() - RUN_STARTED_AT)
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def _work_per_min(stats: dict) -> float:
    elapsed_min = max((time.time() - RUN_STARTED_AT) / 60.0, 1e-9)
    total_work = stats.get("verified", 0) + stats.get("processed", 0)
    return total_work / elapsed_min


def print_status(stats: dict, page: int, card_pos: int, card_total: int, last_status: str):
    msg = (
        f"\r[STATUS] Run #{CURRENT_RUN_NUMBER} | Pg {page} | Card {card_pos}/{card_total} | "
        f"Proc {stats['processed']} | Ver {stats['verified']} | "
        f"SkipFilter {stats['skipped_cards_course_filter']} | "
        f"SkipGoals {stats['skipped_students_missing_goals']} | "
        f"SkipRepeat {stats['skipped_repeat_student']} | "
        f"Err {stats['failed_cards']} | { _elapsed_hms() } | "
        f"{_work_per_min(stats):.1f} work/min | {last_status:<24}"
    )
    print(msg + " " * 10, end="", flush=True)


# =========================
# COURSE SKIP FILTER
# =========================
def _compile_skip_patterns():
    words = [w for w in (SKIP_COURSE_NAME_WORDS or []) if (w or "").strip()]
    if not words:
        return []
    flags = 0 if SKIP_COURSE_NAME_CASE_SENSITIVE else re.IGNORECASE
    return [re.compile(rf"\b{re.escape(w)}\b", flags=flags) for w in words]


SKIP_PATTERNS = _compile_skip_patterns()


def course_name_should_skip(course_name: str) -> bool:
    """
    Determine if a course should be skipped.
    
    Priority:
    1. If allowlist is configured (ONLY_PROCESS_COURSES or ONLY_PROCESS_COURSE_KEYWORDS),
       skip courses NOT in the allowlist
    2. Otherwise, use blocklist (SKIP_COURSE_NAME_WORDS) to skip specific courses
    """
    text = (course_name or "").strip()
    
    # Check if allowlist is configured
    has_allowlist = (ONLY_PROCESS_COURSES and len(ONLY_PROCESS_COURSES) > 0) or \
                   (ONLY_PROCESS_COURSE_KEYWORDS and len(ONLY_PROCESS_COURSE_KEYWORDS) > 0)
    
    if has_allowlist:
        # Check exact match allowlist
        if ONLY_PROCESS_COURSES:
            if text in ONLY_PROCESS_COURSES:
                return False  # Don't skip - exact match found
        
        # Check keyword allowlist
        if ONLY_PROCESS_COURSE_KEYWORDS:
            text_lower = text.lower()
            for keyword in ONLY_PROCESS_COURSE_KEYWORDS:
                if keyword.lower() in text_lower:
                    return False  # Don't skip - keyword match found
        
        # Not in allowlist - skip
        return True
    
    # No allowlist - use blocklist
    if not SKIP_PATTERNS:
        return False
    for pat in SKIP_PATTERNS:
        if pat.search(text):
            return True
    return False


def get_default_goals_for_course(course_name: str) -> tuple[str, str] | None:
    """
    Get default goals for a course based on configuration.
    Returns (primary_goal, secondary_goal) or None if no defaults configured.
    
    Priority:
    1. Exact course name match
    2. Keyword match (course name contains keyword)
    3. Global fallback
    """
    course_name = (course_name or "").strip()
    
    # Priority 1: Exact match
    if COURSE_EXACT_DEFAULT_GOALS:
        if course_name in COURSE_EXACT_DEFAULT_GOALS:
            goals = COURSE_EXACT_DEFAULT_GOALS[course_name]
            log(f"ℹ️ Using exact match default goals for '{course_name}': {goals}")
            return goals
    
    # Priority 2: Keyword match
    if COURSE_KEYWORD_DEFAULT_GOALS:
        course_lower = course_name.lower()
        for keyword, goals in COURSE_KEYWORD_DEFAULT_GOALS.items():
            if keyword.lower() in course_lower:
                log(f"ℹ️ Using keyword '{keyword}' default goals for '{course_name}': {goals}")
                return goals
    
    # Priority 3: Global fallback
    if GLOBAL_DEFAULT_GOALS:
        log(f"ℹ️ Using global default goals for '{course_name}': {GLOBAL_DEFAULT_GOALS}")
        return GLOBAL_DEFAULT_GOALS
    
    return None


# =========================
# PROCESSED CSV (one row per key)
# =========================
CSV_FIELDS = [
    "key",
    "asap_student_id",
    "event_id",
    "enrollments_list_page",
    "card_index",
    "course_name_card",
    "course_code_card",
    "enrollment_date_card",
    "primary_goal",
    "secondary_goal",
    "date_processed",
    "date_verified",
    "date_skipped",
    "date_failed",
    "skip_reason",
    "failure_reason",
]


def load_processed_rows() -> dict:
    rows = {}
    if not os.path.exists(PROCESSED_FILE):
        return rows
    with open(PROCESSED_FILE, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for r in reader:
            k = (r.get("key") or "").strip()
            if k:
                rows[k] = r
    return rows


def save_processed_rows(rows_by_key: dict):
    with open(PROCESSED_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for k in sorted(rows_by_key.keys()):
            row = rows_by_key[k]
            out = {fn: row.get(fn, "") for fn in CSV_FIELDS}
            writer.writerow(out)


def upsert_row(rows_by_key: dict, updates: dict):
    k = updates.get("key")
    if not k:
        return
    base = rows_by_key.get(k, {fn: "" for fn in CSV_FIELDS})
    base.update({fn: updates.get(fn, base.get(fn, "")) for fn in CSV_FIELDS if fn in updates})
    rows_by_key[k] = base
    save_processed_rows(rows_by_key)


# =========================
# ENROLLMENTS LIST PAGE
# =========================
def _has_enrollment_cards() -> bool:
    anchors = driver.find_elements(By.CSS_SELECTOR, "a[id*='ContentPlaceHolder1_rptList_ctrl'][id$='_btnView']")
    return bool(anchors)


def _has_enrollments_pager() -> bool:
    # RadDataPager wrapper (common on this page)
    return bool(driver.find_elements(By.CSS_SELECTOR, "div.rdpWrap"))


def _has_enrollments_goto_controls() -> bool:
    tb = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageTextBox']")
    go = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageButton']")
    return bool(tb and go)


def _body_mentions_no_records() -> bool:
    try:
        body_txt = (driver.find_element(By.TAG_NAME, "body").text or "").lower()
        return ("no records" in body_txt) or ("no enroll" in body_txt) or ("no enrollment" in body_txt)
    except Exception:
        return False


def is_on_enrollments_page() -> bool:
    try:
        return "Enrollments.aspx" in (driver.current_url or "")
    except Exception:
        return False


def is_broken_enrollments_page() -> bool:
    """
    Detects the rare ASAP bug where Enrollments.aspx renders the header/filters,
    but the enrollment cards/pager are missing and there's no 'no records' message.
    """
    if not is_on_enrollments_page():
        return False

    # If the time period select is missing, this might be some other page/error
    if not driver.find_elements(By.ID, TIME_PERIOD_SELECT_ID):
        return False

    cards = _has_enrollment_cards()
    pager = _has_enrollments_pager()
    norec = _body_mentions_no_records()

    # This is the "impossible" state: no cards, no pager, no explicit empty message.
    if (not cards) and (not pager) and (not norec):
        return True

    return False


def wait_enrollments_ready(timeout=25, allow_broken_detection=True):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _has_enrollment_cards():
            return True

        if _has_enrollments_pager():
            return True

        if _body_mentions_no_records():
            return True

        if allow_broken_detection and is_broken_enrollments_page():
            # Signal "ready" so caller can choose recovery strategy
            return True

        time.sleep(0.3)
    return False


def go_to_enrollments():
    driver.get(ENROLLMENTS_URL)
    wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
    ready = wait_enrollments_ready(timeout=25)
    if not ready:
        log("⚠️ Enrollments did not look 'ready' after waiting. Proceeding anyway.")


def ensure_time_period_all_time_periods(timeout=25, on_enrollments_page=True) -> bool:
    """
    Set Time Period dropdown to 'All Time Periods' if present.
    Safe to call repeatedly; it will no-op if already set.
    
    Args:
        timeout: How long to wait for page elements
        on_enrollments_page: If True, waits for enrollment-specific elements after change.
                            If False, just waits for dropdown to settle.
    """
    try:
        selects = driver.find_elements(By.ID, TIME_PERIOD_SELECT_ID)
        if not selects:
            return False

        sel_el = selects[0]
        sel = Select(sel_el)

        current = ""
        try:
            current = (sel.first_selected_option.text or "").strip()
        except Exception:
            pass

        if current == TIME_PERIOD_TARGET_TEXT:
            log("✅ Time Period already set to 'All Time Periods'.")
            return True

        log("Setting Time Period dropdown to 'All Time Periods'...")
        sel.select_by_visible_text(TIME_PERIOD_TARGET_TEXT)

        wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        
        if on_enrollments_page:
            wait_enrollments_ready(timeout=timeout)
        else:
            # Just wait for dropdown to settle with correct value
            time.sleep(1)  # Brief pause for any page refresh to start
            
            def dropdown_settled(_):
                try:
                    sel_check = driver.find_elements(By.ID, TIME_PERIOD_SELECT_ID)
                    if not sel_check:
                        return False
                    s = Select(sel_check[0])
                    return (s.first_selected_option.text or "").strip() == TIME_PERIOD_TARGET_TEXT
                except Exception:
                    return False
            
            WebDriverWait(driver, timeout).until(dropdown_settled)

        selects2 = driver.find_elements(By.ID, TIME_PERIOD_SELECT_ID)
        if selects2:
            sel2 = Select(selects2[0])
            cur2 = (sel2.first_selected_option.text or "").strip()
            if cur2 == TIME_PERIOD_TARGET_TEXT:
                log("✅ Time Period set to 'All Time Periods'.")
                return True

        log("⚠️ Could not verify Time Period selection, continuing best-effort.")
        return True
    except Exception as e:
        log(f"⚠️ Failed setting Time Period dropdown: {repr(e)}")
        return False


def get_current_enrollments_page() -> int | None:
    try:
        cur = driver.find_elements(By.CSS_SELECTOR, "div.rdpNumPart a.rdpCurrentPage span")
        if cur:
            t = (cur[0].text or "").strip()
            if t.isdigit():
                return int(t)
    except Exception:
        pass

    try:
        tb = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageTextBox']")
        if tb:
            v = (tb[0].get_attribute("value") or "").strip()
            if v.isdigit():
                return int(v)
    except Exception:
        pass

    return None


def _wait_enrollments_page_number(target_page: int, timeout=25) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        cur = get_current_enrollments_page()
        if cur == target_page:
            return True
        time.sleep(0.25)
    return False


def set_enrollments_page_via_goto(target_page: int, retries=4) -> bool:
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            tb_list = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageTextBox']")
            go_list = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageButton']")

            if not tb_list or not go_list:
                wait_enrollments_ready(timeout=25)
                tb_list = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageTextBox']")
                go_list = driver.find_elements(By.CSS_SELECTOR, "input[id$='_GoToPageButton']")
                if not tb_list or not go_list:
                    log("⚠️ Could not find GoToPageTextBox/GoToPageButton on enrollments page.")
                    return False

            cur = get_current_enrollments_page()
            if cur == target_page:
                wait_enrollments_ready(timeout=25)
                return True

            tb = tb_list[0]
            go_btn = go_list[0]

            safe_send_keys(tb, str(target_page), label="Enrollments GoToPageTextBox", retries=3, clear=True)
            safe_click(go_btn, label="Enrollments Go button", retries=3)

            wait_enrollments_ready(timeout=25)

            if _wait_enrollments_page_number(target_page, timeout=25):
                wait_enrollments_ready(timeout=25)
                return True

            log(f"⚠️ set_enrollments_page_via_goto attempt {attempt}/{retries} did not verify page {target_page}.")
        except Exception as e:
            last_exc = e
            log(f"⚠️ set_enrollments_page_via_goto failed (attempt {attempt}/{retries}): {repr(e)}")
            time.sleep(0.8)

    if last_exc:
        log(f"⚠️ set_enrollments_page_via_goto ultimately failed: {repr(last_exc)}")
    return False


def try_click_next_page() -> bool:
    cur = get_current_enrollments_page() or 1

    pager_next = driver.find_elements(By.CSS_SELECTOR, "div.rdpWrap input.rdpPageNext")
    for btn in pager_next:
        try:
            if not btn.is_displayed():
                continue
            disabled_attr = btn.get_attribute("disabled")
            cls = (btn.get_attribute("class") or "").lower()
            if disabled_attr is not None:
                continue
            if "disabled" in cls:
                continue

            safe_click(btn, label="Next page (RadDataPager)", retries=3)
            time.sleep(0.8)
            wait_enrollments_ready(timeout=25)

            if _wait_enrollments_page_number(cur + 1, timeout=20):
                return True
            return True
        except Exception:
            continue

    target = cur + 1
    try:
        links = driver.find_elements(By.CSS_SELECTOR, "div.rdpNumPart a span")
        for sp in links:
            try:
                if (sp.text or "").strip() == str(target):
                    a = sp.find_element(By.XPATH, "./ancestor::a[1]")
                    safe_click(a, label=f"Page number {target}", retries=3)
                    time.sleep(0.8)
                    wait_enrollments_ready(timeout=25)
                    if _wait_enrollments_page_number(target, timeout=20):
                        return True
                    return True
            except Exception:
                continue
    except Exception:
        pass

    return set_enrollments_page_via_goto(target, retries=3)


def scan_visible_card_indices(wait_for_cards=True):
    if wait_for_cards:
        t0 = time.time()
        while time.time() - t0 < 14:
            if _has_enrollment_cards():
                break
            # If it looks "broken", stop waiting so recovery can run
            if is_broken_enrollments_page():
                break
            time.sleep(0.25)

    anchors = driver.find_elements(By.CSS_SELECTOR, "a[id*='ContentPlaceHolder1_rptList_ctrl'][id$='_btnView']")
    indices = []
    for a in anchors:
        try:
            aid = a.get_attribute("id") or ""
            m = re.search(r"_rptList_ctrl(\d+)_btnView$", aid)
            if m:
                indices.append(int(m.group(1)))
        except StaleElementReferenceException:
            continue
        except Exception:
            continue
    return sorted(set(indices))


def get_card_container_by_index(i: int):
    el_id = f"ctl00_ContentPlaceHolder1_rptList_ctrl{i}_btnView"
    title_link = driver.find_element(By.ID, el_id)
    return title_link.find_element(By.XPATH, "./ancestor::*[self::table or self::div][1]")


def parse_card_details_by_index(i: int) -> dict:
    el_id = f"ctl00_ContentPlaceHolder1_rptList_ctrl{i}_btnView"
    course_name = driver.find_element(By.ID, el_id).text.strip()
    container = get_card_container_by_index(i)
    text = container.text or ""

    m = re.search(r"\b(\d{3,5}\.\d{2})\b", text)
    course_code = m.group(1) if m else ""

    enrollment_date = ""
    m2 = re.search(r"Enrollment Date:\s*([0-9/:\sAPMapm]+)", text)
    if m2:
        enrollment_date = m2.group(1).strip()

    return {
        "course_name_card": course_name,
        "course_code_card": course_code,
        "enrollment_date_card": enrollment_date,
    }


def click_view_student_by_index(i: int):
    container = get_card_container_by_index(i)
    link = container.find_element(By.XPATH, ".//a[normalize-space()='View Student']")
    safe_click(link, label=f"View Student ctrl{i}", retries=3)


def _fast_back_to_enrollments(max_steps=6) -> bool:
    """
    Try to go back via browser history until we land on Enrollments.aspx.
    This is usually faster than driver.get(ENROLLMENTS_URL).
    """
    if is_on_enrollments_page():
        return True

    for _ in range(max_steps):
        try:
            driver.back()
            wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(0.2)
            if is_on_enrollments_page():
                return True
        except Exception:
            break

    return is_on_enrollments_page()


def _rehydrate_enrollments_hard(target_page: int | None):
    """
    Hard recovery: load enrollments url, ensure time period, and optionally go to page.
    """
    go_to_enrollments()
    ensure_time_period_all_time_periods(timeout=25)
    if target_page:
        if not set_enrollments_page_via_goto(target_page, retries=3):
            log(f"⚠️ Recovery could not verify page {target_page}. Continuing best-effort.")


def recover_to_enrollments_and_page(
    target_page: int | None,
    prefer_fast_back: bool = True,
    broken_retry_budget: int = ENROLLMENTS_BROKEN_MAX_RETRIES,
):
    """
    Recovery policy:
      1) Prefer fast-back (history) to reach Enrollments.aspx.
      2) If not on Enrollments, or if Enrollments is in the "broken blank bug" state,
         do a hard rehydrate using ENROLLMENTS_URL.
    """
    log("🔄 Recovery: returning to Enrollments...")

    # Step 1: fast-back if requested
    if prefer_fast_back and not is_on_enrollments_page():
        if _fast_back_to_enrollments(max_steps=FAST_BACK_MAX_STEPS):
            log("✅ Fast return via back succeeded.")
        else:
            log("⚠️ Fast return via back did not reach Enrollments; using direct URL fallback.")

    if not is_on_enrollments_page():
        log("🔄 Direct navigation to Enrollments URL (fallback).")
        _rehydrate_enrollments_hard(target_page)
        return

    # We ARE on enrollments; wait a moment for it to hydrate
    wait_enrollments_ready(timeout=15)

    # Step 2: broken enrollments bug handling
    retries = 0
    while is_broken_enrollments_page() and retries < broken_retry_budget:
        retries += 1
        log(f"🚨 Detected broken Enrollments render (blank list bug). Rehydrating... (attempt {retries}/{broken_retry_budget})")
        screenshot("broken_enrollments_detected")
        _rehydrate_enrollments_hard(target_page)
        wait_enrollments_ready(timeout=20)

    # Ensure time period (no-op if already correct)
    ensure_time_period_all_time_periods(timeout=25)

    # Best-effort return to target page
    if target_page:
        cur = get_current_enrollments_page()
        if cur != target_page:
            set_enrollments_page_via_goto(target_page, retries=3)

    # Final check: if still broken after retries, leave it logged (main loop will stop or try next logic)
    if is_broken_enrollments_page():
        log("❌ Enrollments still appears broken after retries. Stopping best-effort recovery here (caller may decide next action).")
        screenshot("broken_enrollments_persistent")


# =========================
# TOPS GOALS (NEW TAB)
# =========================
def wait_for_tops_goals_modal_visible():
    wait.until(EC.presence_of_element_located((By.XPATH, "//input[@value='Save changes']")))
    wait.until(EC.presence_of_element_located((By.XPATH, "//input[@value='Close']")))
    wait.until(EC.presence_of_element_located((By.XPATH, "//th[contains(.,'Student ID')]")))


def select_radcombo_value(input_el, target_text: str) -> tuple[bool, bool]:
    """
    Returns (ok, changed).
    changed=True only if we had to select a new value.
    """
    target_norm = normalize_text(target_text)

    current_value = input_el.get_attribute("value") or ""
    log(f"Current combo value: '{current_value}' | Target: '{target_text}'")
    if normalize_text(current_value) == target_norm:
        log("Already set to target; no selection needed.")
        return True, False

    input_id = input_el.get_attribute("id") or ""
    dropdown_id = input_id.replace("_Input", "_DropDown")
    log(f"Dropdown id: {dropdown_id}")

    safe_click(input_el, label="combo input", retries=3)

    dropdown_div = WebDriverWait(driver, 12).until(EC.presence_of_element_located((By.ID, dropdown_id)))
    WebDriverWait(driver, 12).until(lambda d: dropdown_div.is_displayed())

    def dropdown_ready(_):
        items = dropdown_div.find_elements(By.CSS_SELECTOR, "li.rcbItem")
        if not items:
            return False
        for it in items:
            if get_inner_text(it).strip():
                return True
        return False

    WebDriverWait(driver, 10).until(dropdown_ready)

    items = dropdown_div.find_elements(By.CSS_SELECTOR, "li.rcbItem")

    normalized_items = []
    for it in items:
        t = get_inner_text(it).strip()
        if not t:
            continue
        normalized_items.append((it, normalize_text(t), t))

    match_el = None
    for (it, norm, _raw) in normalized_items:
        if norm == target_norm:
            match_el = it
            break
    if not match_el:
        for (it, norm, _raw) in normalized_items:
            if target_norm in norm:
                match_el = it
                break

    if not match_el:
        log("❌ Could not find target in dropdown.")
        log("Visible dropdown items:")
        for (_, _, raw) in normalized_items:
            log(f"  - {raw}")
        return False, False

    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", match_el)
    time.sleep(0.05)
    driver.execute_script("arguments[0].click();", match_el)

    try:
        WebDriverWait(driver, 10).until(
            lambda d: normalize_text(d.find_element(By.ID, input_id).get_attribute("value") or "") == target_norm
        )
        return True, True
    except TimeoutException:
        new_val = driver.find_element(By.ID, input_id).get_attribute("value") or ""
        log(f"❌ Selected item but input did not update. Value now: '{new_val}'")
        return False, False


def find_tops_row_for_student_id(student_id_text: str):
    row_xpath = f"//tr[td[1][normalize-space()='{student_id_text}']]"
    return WebDriverWait(driver, 12).until(EC.presence_of_element_located((By.XPATH, row_xpath)))


def set_goals_for_student_row(student_id_text: str, goal1_text: str, goal2_text: str) -> tuple[bool, bool]:
    """
    Returns (ok, changed_any)
    """
    row = find_tops_row_for_student_id(student_id_text)
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", row)
    time.sleep(0.1)

    goal1_input = row.find_element(By.XPATH, ".//input[contains(@id,'_rcbGoal1_Input')]")
    goal2_input = row.find_element(By.XPATH, ".//input[contains(@id,'_rcbGoal2_Input')]")

    log(f"Setting goals for Student ID row: {student_id_text}")

    log("---- Goal 1 ----")
    ok1, ch1 = select_radcombo_value(goal1_input, goal1_text)
    log(f"Goal 1 result: {ok1} | changed={ch1}")

    log("---- Goal 2 ----")
    ok2, ch2 = select_radcombo_value(goal2_input, goal2_text)
    log(f"Goal 2 result: {ok2} | changed={ch2}")

    return (ok1 and ok2), (ch1 or ch2)


def open_tops_in_new_tab_and_set_or_verify(student_id: str, event_id: str, goal1: str, goal2: str) -> tuple[bool, bool]:
    """
    Do TOPS work in a new tab so StudentDetail grid state never resets.
    Returns (ok, changed_any).
    """
    tops_url = f"https://app.asapconnected.com/Topspro.aspx?EventID={event_id}"
    original = driver.current_window_handle
    _open_in_new_tab(tops_url)

    try:
        log(f"TOPS URL: {tops_url}")
        wait.until(EC.element_to_be_clickable((By.LINK_TEXT, "TOPS Goals"))).click()
        wait_for_tops_goals_modal_visible()

        ok, changed_any = set_goals_for_student_row(student_id, goal1, goal2)
        if not ok:
            raise RuntimeError("Goal selection returned False (could not pick one or both goals).")

        if changed_any:
            log("✍️ Goals needed changes; clicking Save changes.")
            wait.until(EC.element_to_be_clickable((By.XPATH, "//input[@value='Save changes']"))).click()
        else:
            log("✅ Goals already correct; no Save needed (verification).")

        wait.until(EC.element_to_be_clickable((By.XPATH, "//input[@value='Close']"))).click()
        return True, changed_any
    finally:
        _close_current_tab_and_return(original)


# =========================
# STUDENT DETAIL GRID
# =========================
def _wait_student_grid_present(timeout=25):
    WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, "EnnrollmentsGrid")))


def _grid_loading_mask_visible() -> bool:
    masks = driver.find_elements(
        By.CSS_SELECTOR,
        "#EnnrollmentsGrid .k-loading-mask, #EnnrollmentsGrid .k-loading-image, .k-loading-mask"
    )
    for m in masks:
        try:
            if m.is_displayed():
                return True
        except Exception:
            continue
    return False


def _grid_has_cells() -> bool:
    return bool(driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid td[role='gridcell']"))


def _grid_has_norecords() -> bool:
    if driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid .k-grid-norecords"):
        return True
    try:
        grid_text = (driver.find_element(By.ID, "EnnrollmentsGrid").text or "").lower()
        if "no records" in grid_text or "no items" in grid_text or "no enroll" in grid_text:
            return True
    except Exception:
        pass
    return False


def _wait_student_grid_settled(timeout=25, grace_after_mask_gone=2.0) -> bool:
    t0 = time.time()
    mask_seen = False
    mask_cleared_at = None

    while time.time() - t0 < timeout:
        vis = _grid_loading_mask_visible()
        if vis:
            mask_seen = True
            mask_cleared_at = None
            time.sleep(0.2)
            continue

        if mask_seen and mask_cleared_at is None:
            mask_cleared_at = time.time()

        if _grid_has_cells():
            return True
        if _grid_has_norecords():
            return True

        if not mask_seen:
            time.sleep(0.2)
            continue

        if mask_cleared_at is not None and (time.time() - mask_cleared_at) >= grace_after_mask_gone:
            return True

        time.sleep(0.2)

    return False


def _student_grid_info_text() -> str:
    infos = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid .k-pager-info")
    if not infos:
        return ""
    return (get_inner_text(infos[0]) or "").strip()


def _student_grid_first_button():
    cands = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid a.k-link.k-pager-nav.k-pager-first")
    if cands:
        return cands[0]
    cands = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid .k-pager-wrap a[title*='first']")
    if cands:
        return cands[0]
    cands = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid .k-pager-wrap a[aria-label*='first']")
    if cands:
        return cands[0]
    return None


def _student_grid_first_enabled() -> bool:
    btn = _student_grid_first_button()
    if not btn:
        return False
    try:
        cls = (btn.get_attribute("class") or "").lower()
        if "k-state-disabled" in cls or "disabled" in cls:
            return False
        return btn.is_displayed()
    except Exception:
        return False


def _student_grid_next_button():
    cands = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid a.k-link.k-pager-nav.k-pager-next")
    if cands:
        return cands[0]
    cands = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid .k-pager-wrap a[title*='next']")
    if cands:
        return cands[0]
    cands = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid .k-pager-wrap a[aria-label*='next']")
    if cands:
        return cands[0]
    return None


def _student_grid_next_enabled() -> bool:
    btn = _student_grid_next_button()
    if not btn:
        return False
    try:
        cls = (btn.get_attribute("class") or "").lower()
        if "k-state-disabled" in cls or "disabled" in cls:
            return False
        return btn.is_displayed()
    except Exception:
        return False


def _student_grid_go_to_first_page_if_possible():
    if _student_grid_first_enabled():
        btn = _student_grid_first_button()
        safe_click(btn, label="Student grid first page", retries=3)
        time.sleep(0.8)
        _wait_student_grid_settled(timeout=25, grace_after_mask_gone=2.0)


def _try_set_historical_checkbox(enabled: bool) -> bool:
    cbs = driver.find_elements(By.ID, "CBHistory")
    if not cbs:
        cbs = driver.find_elements(By.ID, "CbHistory")
    if not cbs:
        return False

    cb = cbs[0]
    try:
        current = _is_checked_checkbox(cb)
        if current == enabled:
            log(f"Historical enrollments checkbox is already {'enabled' if enabled else 'disabled'}.")
            return False

        log(f"{'Enabling' if enabled else 'Disabling'} 'Show Historical Enrollments'...")
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", cb)
        time.sleep(0.1)

        lab_for = cb.get_attribute("id") or "CBHistory"
        labels = driver.find_elements(By.CSS_SELECTOR, f"label[for='{lab_for}']")
        if labels:
            safe_click(labels[0], label="Historical checkbox label", retries=3)
        else:
            safe_click(cb, label="Historical enrollments checkbox", retries=3)

        t0 = time.time()
        while time.time() - t0 < 10:
            now = _is_checked_checkbox(cb)
            if now == enabled:
                log(f"✅ Historical enrollments checkbox is now {'checked' if enabled else 'unchecked'}.")
                _wait_student_grid_settled(timeout=25, grace_after_mask_gone=2.0)
                return True
            time.sleep(0.2)

        log("⚠️ Clicked historical checkbox but it did not reach the desired checked state.")
        return False
    except Exception as e:
        log(f"⚠️ Failed toggling historical enrollments checkbox: {repr(e)}")
        return False


def _extract_event_id_from_classdetail_url(url: str):
    parsed = urlparse(url)
    return parse_qs(parsed.query).get("cid", [None])[0]


def _open_class_in_new_tab_and_get_event_id(class_url: str) -> str:
    original = driver.current_window_handle
    _open_in_new_tab(class_url)

    try:
        try:
            vc = WebDriverWait(driver, 10).until(
                EC.element_to_be_clickable((By.ID, "ContentPlaceHolder1_linkViewClass"))
            )
            safe_click(vc, label="View Class", retries=3)
            WebDriverWait(driver, 15).until(EC.url_contains("ClassDetail.aspx"))
        except TimeoutException:
            pass

        if "ClassDetail.aspx" not in (driver.current_url or ""):
            time.sleep(1.0)

        event_id = _extract_event_id_from_classdetail_url(driver.current_url)
        if not event_id:
            raise RuntimeError(f"Could not extract cid from ClassDetail URL: {driver.current_url}")

        return event_id
    finally:
        _close_current_tab_and_return(original)


def _get_course_links_on_current_student_grid_page():
    rows = driver.find_elements(By.CSS_SELECTOR, "#EnnrollmentsGrid tr[role='row']")
    out = []
    for r in rows:
        try:
            cells = r.find_elements(By.CSS_SELECTOR, "td[role='gridcell']")
            if len(cells) < 2:
                continue
            code = (cells[0].text or "").strip()
            links = cells[1].find_elements(By.TAG_NAME, "a")
            if not links:
                continue
            link = links[0]
            name = (link.text or cells[1].text or "").strip()
            href = (link.get_attribute("href") or "").strip()
            if not href:
                continue
            out.append({"code": code, "name": name, "url": href})
        except StaleElementReferenceException:
            continue
        except Exception:
            continue
    return out


def _process_student_grid_pages_for_eventids(
    student_id: str,
    goal1: str,
    goal2: str,
    processed_keys: set,
    rows_by_key: dict,
    enrollments_list_page: int,
    card_details: dict,
    card_index: int,
    allow_event_ids: set | None,
    deny_event_ids: set | None,
    stats: dict,
) -> tuple[set, bool]:
    """
    Returns (discovered_event_ids, any_work_done_for_this_student)

    - processed increment: if goals actually had to change (changed_any=True)
    - verified increment: if no change needed (changed_any=False)
    """
    discovered = set()
    page_guard = 0
    any_work = False

    while True:
        page_guard += 1
        if page_guard > 250:
            raise RuntimeError("Student grid paging exceeded safety limit (possible loop).")

        info = _student_grid_info_text()
        if info:
            log(f"Student grid pager: {info}")

        settled = _wait_student_grid_settled(timeout=25, grace_after_mask_gone=2.0)
        if not settled:
            raise TimeoutException("Student enrollments grid did not settle in time.")

        if _grid_has_norecords():
            log("Student enrollments grid shows no records.")
            return discovered, any_work

        links = _get_course_links_on_current_student_grid_page()
        if not links:
            log("Student enrollments grid has no course links on this page (treating as empty).")
            return discovered, any_work

        for item in links:
            processed_key = None
            event_id = None
            try:
                event_id = _open_class_in_new_tab_and_get_event_id(item["url"])

                if event_id in discovered:
                    log(f"🔁 Duplicate event_id seen again on this phase; skipping: {event_id}")
                    continue
                discovered.add(event_id)

                if allow_event_ids is not None and event_id not in allow_event_ids:
                    continue
                if deny_event_ids is not None and event_id in deny_event_ids:
                    continue

                processed_key = f"{student_id}|{event_id}"
                log(f"Computed processed key: {processed_key}")

                already = processed_key in processed_keys
                if already and not VERIFY_PROCESSED:
                    log("✅ Already processed; VERIFY_PROCESSED=False so skipping.")
                    continue

                ok, changed_any = open_tops_in_new_tab_and_set_or_verify(student_id, event_id, goal1, goal2)
                if not ok:
                    raise RuntimeError("TOPS goal operation returned not-ok.")

                any_work = True

                base_updates = {
                    "key": processed_key,
                    "asap_student_id": student_id,
                    "event_id": event_id,
                    "enrollments_list_page": str(enrollments_list_page),
                    "card_index": str(card_index),
                    "course_name_card": card_details.get("course_name_card", ""),
                    "course_code_card": card_details.get("course_code_card", ""),
                    "enrollment_date_card": card_details.get("enrollment_date_card", ""),
                    "primary_goal": goal1,
                    "secondary_goal": goal2,
                    "skip_reason": "",
                    "failure_reason": "",
                }

                if changed_any:
                    stats["processed"] += 1
                    base_updates["date_processed"] = _ts_12h()
                    log(f"✅ Processed (needed changes): {processed_key}")
                else:
                    stats["verified"] += 1
                    base_updates["date_verified"] = _ts_12h()
                    log(f"✅ Verified (no changes needed): {processed_key}")

                upsert_row(rows_by_key, base_updates)
                processed_keys.add(processed_key)

            except Exception as e:
                stats["failed_cards"] += 1
                log_exception(f"Student {student_id} grid item ({item.get('code','')} {item.get('name','')})", e)

                # Best-effort failure row if we know the key
                try:
                    if processed_key:
                        upsert_row(
                            rows_by_key,
                            {
                                "key": processed_key,
                                "asap_student_id": student_id,
                                "event_id": event_id or "",
                                "enrollments_list_page": str(enrollments_list_page),
                                "card_index": str(card_index),
                                "course_name_card": card_details.get("course_name_card", ""),
                                "course_code_card": card_details.get("course_code_card", ""),
                                "enrollment_date_card": card_details.get("enrollment_date_card", ""),
                                "primary_goal": goal1,
                                "secondary_goal": goal2,
                                "date_failed": _ts_12h(),
                                "failure_reason": repr(e),
                            },
                        )
                except Exception:
                    pass

                try:
                    _wait_student_grid_present(timeout=10)
                except Exception:
                    pass

        if _student_grid_next_enabled():
            btn = _student_grid_next_button()
            safe_click(btn, label="Student grid next page", retries=3)
            time.sleep(0.8)
            continue

        return discovered, any_work


def process_student_current_then_historical(
    student_id: str,
    goal1: str,
    goal2: str,
    processed_keys: set,
    rows_by_key: dict,
    enrollments_list_page: int,
    card_details: dict,
    card_index: int,
    stats: dict,
) -> bool:
    """
    Returns True if we actually did any per-event processing/verifying for this student.
    """
    _wait_student_grid_present(timeout=25)

    # Phase 1: CURRENT
    _try_set_historical_checkbox(False)
    _student_grid_go_to_first_page_if_possible()

    log("===== STUDENT PHASE 1: CURRENT enrollments (all pages) =====")
    current_event_ids, any_work_1 = _process_student_grid_pages_for_eventids(
        student_id=student_id,
        goal1=goal1,
        goal2=goal2,
        processed_keys=processed_keys,
        rows_by_key=rows_by_key,
        enrollments_list_page=enrollments_list_page,
        card_details=card_details,
        card_index=card_index,
        allow_event_ids=None,
        deny_event_ids=None,
        stats=stats,
    )

    # Phase 2: HISTORICAL
    _try_set_historical_checkbox(True)
    _student_grid_go_to_first_page_if_possible()

    log("===== STUDENT PHASE 2: HISTORICAL enrollments (all pages) =====")
    _process_student_grid_pages_for_eventids(
        student_id=student_id,
        goal1=goal1,
        goal2=goal2,
        processed_keys=processed_keys,
        rows_by_key=rows_by_key,
        enrollments_list_page=enrollments_list_page,
        card_details=card_details,
        card_index=card_index,
        allow_event_ids=None,
        deny_event_ids=current_event_ids,
        stats=stats,
    )

    return bool(any_work_1 or len(current_event_ids) > 0)


# =========================
# ONE ENROLLMENTS CARD -> STUDENT WORK
# =========================
def _read_student_id_and_goals_from_student_detail(course_name: str = ""):
    student_id = wait.until(
        EC.presence_of_element_located(
            (By.XPATH, "//td[normalize-space()='ASAP Student ID:']/following-sibling::td[1]")
        )
    ).text.strip()

    primary_cells = driver.find_elements(By.XPATH, "//td[normalize-space()='Primary Goal']/following-sibling::td[1]")
    secondary_cells = driver.find_elements(By.XPATH, "//td[normalize-space()='Secondary Goal']/following-sibling::td[1]")

    primary_goal_text = (primary_cells[0].text or "").strip() if primary_cells else ""
    secondary_goal_text = (secondary_cells[0].text or "").strip() if secondary_cells else ""

    if normalize_text(primary_goal_text) in ("", "n/a", "none"):
        primary_goal_text = ""
    if normalize_text(secondary_goal_text) in ("", "n/a"):
        secondary_goal_text = ""

    tops_goal_1 = GOAL_MAPPING.get(primary_goal_text)
    tops_goal_2 = GOAL_MAPPING.get(secondary_goal_text)

    if tops_goal_2 is None and secondary_goal_text.strip() == "N - None" and ALLOW_SECONDARY_NONE_FALLBACK:
        log(f"ℹ️ Secondary Goal is 'N - None'; using fallback: {SECONDARY_NONE_FALLBACK}")
        tops_goal_2 = SECONDARY_NONE_FALLBACK

    log(f"Student ID: {student_id}")
    log(f"Primary Goal: {primary_goal_text} -> {tops_goal_1}")
    log(f"Secondary Goal: {secondary_goal_text} -> {tops_goal_2}")

    # If either goal is missing, try to get defaults based on course name
    if not tops_goal_1 or not tops_goal_2:
        default_goals = get_default_goals_for_course(course_name)
        if default_goals:
            if not tops_goal_1:
                tops_goal_1 = default_goals[0]
                log(f"ℹ️ Using default Primary Goal: {tops_goal_1}")
            if not tops_goal_2:
                tops_goal_2 = default_goals[1]
                log(f"ℹ️ Using default Secondary Goal: {tops_goal_2}")

    if not tops_goal_1 or not tops_goal_2:
        log("⚠️ Goals missing or not recognized on Student Detail page; skipping this student.")
        return student_id, None, None, primary_goal_text, secondary_goal_text

    return student_id, tops_goal_1, tops_goal_2, primary_goal_text, secondary_goal_text


def process_one_card(
    ctrl_index: int,
    processed_keys: set,
    rows_by_key: dict,
    enrollments_list_page: int,
    stats: dict,
    session_completed_students: set,
) -> tuple[str, bool]:
    """
    Returns (status, did_navigate_away)
    did_navigate_away=True only when we clicked into View Student (or otherwise left the list view).
    """
    log(f"\n========== Processing card index ctrl{ctrl_index} ==========")

    title_id = f"ctl00_ContentPlaceHolder1_rptList_ctrl{ctrl_index}_btnView"
    if not driver.find_elements(By.ID, title_id):
        log(f"⚠️ ctrl{ctrl_index} not present anymore (list refreshed). Will re-scan.")
        return "card_missing_rescan", False

    card_details = parse_card_details_by_index(ctrl_index)
    log(f"Card ctrl{ctrl_index} details: {card_details}")

    # Fast skip: course filter (no navigation)
    if course_name_should_skip(card_details.get("course_name_card", "")):
        stats["skipped_cards_course_filter"] += 1
        log(f"⏭️ Skipping card due to course filter match: '{card_details.get('course_name_card','')}'")
        return "skipped_filter", False

    # Navigate to student
    click_view_student_by_index(ctrl_index)
    wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
    _wait_student_grid_present(timeout=25)

    student_id, goal1, goal2, raw_p, raw_s = _read_student_id_and_goals_from_student_detail(
        course_name=card_details.get("course_name_card", "")
    )

    # Track unique students visited across all runs (count everyone whose page we open)
    if student_id and student_id not in ALL_UNIQUE_STUDENTS_VISITED:
        ALL_UNIQUE_STUDENTS_VISITED.add(student_id)
        stats["new_unique_students_visited"] += 1

    # Session-only skip: already completed student
    if student_id and student_id in session_completed_students:
        stats["skipped_repeat_student"] += 1
        log(f"⏭️ Skipping student already completed this session: {student_id}")
        return "skipped_repeat_student", True

    if not goal1 or not goal2:
        stats["skipped_students_missing_goals"] += 1
        return "skipped_missing_goals", True

    did_any_work = process_student_current_then_historical(
        student_id=student_id,
        goal1=goal1,
        goal2=goal2,
        processed_keys=processed_keys,
        rows_by_key=rows_by_key,
        enrollments_list_page=enrollments_list_page,
        card_details=card_details,
        card_index=ctrl_index,
        stats=stats,
    )

    session_completed_students.add(student_id)

    return ("student_completed" if did_any_work else "student_completed_no_events"), True


# =========================
# COERCE/HELPER
# =========================
def _coerce_page(value, default=None):
    if value is None:
        return default
    try:
        iv = int(value)
        if iv < 1:
            return default
        return iv
    except Exception:
        return default


# =========================
# SESSION CHECK (is browser still logged in?)
# =========================
LOGGED_IN_URL = "https://admin.asapconnected.com/home"


def wait_for_login(timeout_minutes=30):
    """
    Wait for user to log in by detecting when they reach the admin home page.
    """
    log("⏳ Waiting for login... (watching for admin home page)")
    log(f"   Please log in to ASAP Connected in the browser window.")
    log(f"   The script will auto-continue when you reach: {LOGGED_IN_URL}")
    
    timeout_seconds = timeout_minutes * 60
    t0 = time.time()
    check_interval = 1  # Check every second
    
    while time.time() - t0 < timeout_seconds:
        try:
            current_url = driver.current_url.lower()
            if "admin.asapconnected.com/home" in current_url:
                log("✅ Login detected! Continuing...")
                return True
        except Exception:
            pass
        time.sleep(check_interval)
    
    log(f"⚠️ Timeout after {timeout_minutes} minutes waiting for login.")
    return False


def is_session_valid() -> bool:
    """
    Check if the browser session is still valid (logged in).
    Returns True if we can access the enrollments page.
    """
    try:
        driver.get(ENROLLMENTS_URL)
        wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        time.sleep(1)
        
        # Check if we were redirected to login page
        current_url = driver.current_url.lower()
        if "login" in current_url or "signin" in current_url or "default.aspx" in current_url:
            # Check if there's a login form visible
            login_forms = driver.find_elements(By.CSS_SELECTOR, "input[type='password']")
            if login_forms:
                return False
        
        # Check if we can see enrollment-related elements
        if _has_enrollment_cards() or _has_enrollments_pager() or _body_mentions_no_records():
            return True
        
        # Check for time period dropdown (another sign we're on the right page)
        if driver.find_elements(By.ID, TIME_PERIOD_SELECT_ID):
            return True
            
        return False
    except Exception as e:
        log(f"⚠️ Session check failed: {repr(e)}")
        return False


def wait_for_manual_login():
    """Wait for user to manually log in again."""
    log("⚠️ Session appears to have expired or browser was closed.")
    if not wait_for_login():
        log("❌ Login timeout. Please restart the script.")
        raise RuntimeError("Login timeout")
    
    try:
        wait.until(EC.element_to_be_clickable((By.LINK_TEXT, "Return to ASAP Classic"))).click()
    except Exception:
        pass


# =========================
# SINGLE RUN (one complete pass through enrollments)
# =========================
def run_single_pass(
    rows_by_key: dict,
    processed_keys: set,
) -> dict:
    """
    Execute a single pass through all enrollment pages.
    Returns stats dict for this run.
    """
    global CURRENT_RUN_NUMBER, RUN_STARTED_AT
    
    CURRENT_RUN_NUMBER += 1
    RUN_STARTED_AT = time.time()
    
    log(f"\n{'='*60}")
    log(f"===== STARTING RUN #{CURRENT_RUN_NUMBER} at {_ts()} =====")
    log(f"{'='*60}")
    
    stats = {
        "processed": 0,
        "verified": 0,
        "failed_cards": 0,
        "new_unique_students_visited": 0,
        "skipped_students_missing_goals": 0,
        "skipped_cards_course_filter": 0,
        "skipped_repeat_student": 0,
    }
    
    session_completed_students = set()
    
    # Check if session is still valid
    if not is_session_valid():
        wait_for_manual_login()
    
    go_to_enrollments()
    ensure_time_period_all_time_periods(timeout=25)
    
    start_page = _coerce_page(START_ENROLLMENTS_PAGE, default=1) or 1
    end_page = _coerce_page(END_ENROLLMENTS_PAGE, default=None)
    
    if end_page is not None and end_page < start_page:
        log(f"⚠️ END_ENROLLMENTS_PAGE ({end_page}) < START_ENROLLMENTS_PAGE ({start_page}); swapping.")
        start_page, end_page = end_page, start_page
    
    current_page = start_page
    
    if not set_enrollments_page_via_goto(current_page, retries=4):
        log(f"⚠️ Could not navigate to START_ENROLLMENTS_PAGE={current_page}. Proceeding from whatever page is visible.")
        cur = get_current_enrollments_page()
        if cur:
            current_page = cur
    
    while True:
        if end_page is not None and current_page > end_page:
            log(f"Reached END_ENROLLMENTS_PAGE={end_page}. Stopping.")
            break
        
        log(f"\n===== ENROLLMENTS PAGE {current_page} =====")
        wait_enrollments_ready(timeout=25)
        
        if is_broken_enrollments_page():
            log("🚨 Enrollments appears broken at page start. Attempting rehydrate...")
            recover_to_enrollments_and_page(
                target_page=current_page,
                prefer_fast_back=False,
            )
        
        seen_on_this_page = set()
        
        while True:
            wait_enrollments_ready(timeout=25)
            
            indices = scan_visible_card_indices(wait_for_cards=True)
            log(f"Visible ctrl indices on this page: {indices}")
            
            if not indices:
                if is_broken_enrollments_page():
                    log("🚨 No cards and page looks broken (blank list bug). Rehydrating...")
                    recover_to_enrollments_and_page(
                        target_page=current_page,
                        prefer_fast_back=False,
                    )
                    indices = scan_visible_card_indices(wait_for_cards=True)
                    log(f"Visible ctrl indices after rehydrate: {indices}")
                else:
                    log("⚠️ No cards detected. Attempting recovery back to enrollments ...")
                    recover_to_enrollments_and_page(
                        target_page=current_page,
                        prefer_fast_back=PREFER_FAST_BACK_RECOVERY,
                    )
                    indices = scan_visible_card_indices(wait_for_cards=True)
                    log(f"Visible ctrl indices after recovery: {indices}")
            
            if not indices:
                log("No enrollment cards found on this page.")
                break
            
            candidate = None
            for i in indices:
                if i not in seen_on_this_page:
                    candidate = i
                    break
            
            if candidate is None:
                break
            
            seen_on_this_page.add(candidate)
            
            card_total = len(indices)
            card_pos = indices.index(candidate) + 1 if candidate in indices else len(seen_on_this_page)
            
            did_navigate_away = False
            last_status = "unknown"
            
            try:
                last_status, did_navigate_away = process_one_card(
                    candidate,
                    processed_keys,
                    rows_by_key,
                    enrollments_list_page=current_page,
                    stats=stats,
                    session_completed_students=session_completed_students,
                )
            except Exception as e:
                stats["failed_cards"] += 1
                last_status = "error"
                log_exception(f"Process card ctrl{candidate}", e)
            
            print_status(stats, current_page, card_pos, card_total, last_status)
            
            if did_navigate_away:
                recover_to_enrollments_and_page(
                    target_page=current_page,
                    prefer_fast_back=PREFER_FAST_BACK_RECOVERY,
                )
                time.sleep(0.15)
        
        if end_page is not None and current_page >= end_page:
            log(f"Reached END_ENROLLMENTS_PAGE={end_page}. Stopping.")
            break
        
        if not is_on_enrollments_page():
            recover_to_enrollments_and_page(
                target_page=current_page,
                prefer_fast_back=PREFER_FAST_BACK_RECOVERY,
            )
        
        if is_broken_enrollments_page():
            log("🚨 Enrollments looks broken before attempting Next Page. Rehydrating...")
            recover_to_enrollments_and_page(
                target_page=current_page,
                prefer_fast_back=False,
            )
        
        if try_click_next_page():
            current_page += 1
            continue
        
        log("No next page detected. Stopping.")
        break
    
    print()
    log(f"===== RUN #{CURRENT_RUN_NUMBER} SUMMARY =====")
    log(f"Processed (goals changed): {stats['processed']}")
    log(f"Verified (no changes needed): {stats['verified']}")
    log(f"New unique students visited: {stats['new_unique_students_visited']}")
    log(f"Skipped cards (course filter): {stats['skipped_cards_course_filter']}")
    log(f"Skipped students (missing/unrecognized goals): {stats['skipped_students_missing_goals']}")
    log(f"Skipped students (repeat same session): {stats['skipped_repeat_student']}")
    log(f"Failed cards: {stats['failed_cards']}")
    log(f"Run duration: {_elapsed_hms()}")
    
    return stats


# =========================
# SCHEDULING FUNCTIONS
# =========================
def parse_scheduled_times(times_list: list[str]) -> list[tuple[int, int]]:
    """Parse list of "HH:MM" strings into list of (hour, minute) tuples."""
    parsed = []
    for t in times_list:
        try:
            parts = t.strip().split(":")
            if len(parts) == 2:
                hour = int(parts[0])
                minute = int(parts[1])
                if 0 <= hour <= 23 and 0 <= minute <= 59:
                    parsed.append((hour, minute))
                else:
                    log(f"⚠️ Invalid time '{t}' - hour must be 0-23, minute must be 0-59")
            else:
                log(f"⚠️ Invalid time format '{t}' - use HH:MM")
        except ValueError as e:
            log(f"⚠️ Could not parse time '{t}': {e}")
    return sorted(parsed)


def parse_time_string(time_str: str) -> tuple[int, int] | None:
    """Parse a single "HH:MM" string into (hour, minute) tuple."""
    if not time_str or not time_str.strip():
        return None
    try:
        parts = time_str.strip().split(":")
        if len(parts) == 2:
            hour = int(parts[0])
            minute = int(parts[1])
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return (hour, minute)
    except ValueError:
        pass
    log(f"⚠️ Could not parse time '{time_str}' - use HH:MM format")
    return None


def is_within_interval_window(start_time: tuple[int, int] | None, end_time: tuple[int, int] | None) -> bool:
    """Check if current time is within the interval start/end window."""
    if start_time is None and end_time is None:
        return True  # No boundaries, always within window
    
    now = datetime.now()
    current_minutes = now.hour * 60 + now.minute
    
    start_minutes = 0
    if start_time:
        start_minutes = start_time[0] * 60 + start_time[1]
    
    end_minutes = 24 * 60 - 1  # 23:59
    if end_time:
        end_minutes = end_time[0] * 60 + end_time[1]
    
    return start_minutes <= current_minutes <= end_minutes


def get_next_interval_window_start(start_time: tuple[int, int] | None) -> datetime:
    """Get the next time the interval window opens (today or tomorrow)."""
    now = datetime.now()
    
    if start_time is None:
        # No start boundary - next window is tomorrow at midnight
        tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return tomorrow
    
    today_start = now.replace(hour=start_time[0], minute=start_time[1], second=0, microsecond=0)
    
    if now < today_start:
        return today_start
    else:
        # Start time already passed today, return tomorrow's start
        return today_start + timedelta(days=1)


def get_next_scheduled_time(scheduled_times: list[tuple[int, int]]) -> datetime:
    """Get the next scheduled run time."""
    now = datetime.now()
    today = now.date()
    
    # Check for remaining times today
    for hour, minute in scheduled_times:
        scheduled = datetime.combine(today, datetime.min.time().replace(hour=hour, minute=minute))
        if scheduled > now:
            return scheduled
    
    # No more times today, use first time tomorrow
    if scheduled_times:
        hour, minute = scheduled_times[0]
        tomorrow = today + timedelta(days=1)
        return datetime.combine(tomorrow, datetime.min.time().replace(hour=hour, minute=minute))
    
    return None


def get_next_interval_time(interval_minutes: int, start_time: tuple[int, int] | None, end_time: tuple[int, int] | None) -> datetime:
    """Get the next run time based on interval, respecting time boundaries."""
    next_run = datetime.now() + timedelta(minutes=interval_minutes)
    
    # If no boundaries, just return the next interval time
    if start_time is None and end_time is None:
        return next_run
    
    # Check if next_run falls within the window
    next_minutes = next_run.hour * 60 + next_run.minute
    
    start_minutes = 0
    if start_time:
        start_minutes = start_time[0] * 60 + start_time[1]
    
    end_minutes = 24 * 60 - 1
    if end_time:
        end_minutes = end_time[0] * 60 + end_time[1]
    
    if start_minutes <= next_minutes <= end_minutes:
        return next_run
    
    # Next run is outside window - return next window start
    return get_next_interval_window_start(start_time)


def format_wait_time(seconds: float) -> str:
    """Format seconds into human-readable string."""
    if seconds < 60:
        return f"{int(seconds)} seconds"
    elif seconds < 3600:
        minutes = int(seconds / 60)
        secs = int(seconds % 60)
        return f"{minutes}m {secs}s"
    else:
        hours = int(seconds / 3600)
        minutes = int((seconds % 3600) / 60)
        return f"{hours}h {minutes}m"


def check_daily_run_limit() -> bool:
    """Check if we've exceeded the daily run limit."""
    global RUNS_TODAY, LAST_RUN_DATE
    
    today = datetime.now().date()
    
    # Reset counter if it's a new day
    if LAST_RUN_DATE != today:
        RUNS_TODAY = 0
        LAST_RUN_DATE = today
    
    if MAX_RUNS_PER_DAY is not None and RUNS_TODAY >= MAX_RUNS_PER_DAY:
        return False
    
    return True


def increment_daily_run_count():
    """Increment the daily run counter."""
    global RUNS_TODAY, LAST_RUN_DATE
    
    today = datetime.now().date()
    if LAST_RUN_DATE != today:
        RUNS_TODAY = 0
        LAST_RUN_DATE = today
    
    RUNS_TODAY += 1


# =========================
# MAIN WITH SCHEDULING
# =========================
def main():
    global driver, wait, RUNS_TODAY, LAST_RUN_DATE
    
    log("===== ASAP BOT WITH SCHEDULING - START =====")
    
    # Validate scheduling config
    use_interval = ENABLE_SCHEDULING and RUN_INTERVAL_MINUTES is not None and RUN_INTERVAL_MINUTES > 0
    use_scheduled = ENABLE_SCHEDULING and SCHEDULED_TIMES and len(SCHEDULED_TIMES) > 0
    
    if use_interval and use_scheduled:
        log("⚠️ Both interval and scheduled times are set. Using SCHEDULED_TIMES.")
        use_interval = False
    
    if ENABLE_SCHEDULING and not use_interval and not use_scheduled:
        log("⚠️ ENABLE_SCHEDULING is True but no valid schedule configured.")
        log("   Set RUN_INTERVAL_MINUTES or SCHEDULED_TIMES, or set ENABLE_SCHEDULING=False")
    
    if not ENABLE_SCHEDULING:
        log("ℹ️ Scheduling disabled (ENABLE_SCHEDULING=False). Will run once and exit.")
    
    scheduled_times_parsed = []
    if use_scheduled:
        scheduled_times_parsed = parse_scheduled_times(SCHEDULED_TIMES)
        if scheduled_times_parsed:
            times_str = ", ".join([f"{h:02d}:{m:02d}" for h, m in scheduled_times_parsed])
            log(f"📅 Scheduled times: {times_str}")
        else:
            log("⚠️ No valid scheduled times parsed. Will run once and exit.")
            use_scheduled = False
    
    # Parse interval time boundaries
    interval_start = None
    interval_end = None
    if use_interval:
        log(f"⏱️ Interval mode: Running every {RUN_INTERVAL_MINUTES} minutes")
        interval_start = parse_time_string(INTERVAL_START_TIME)
        interval_end = parse_time_string(INTERVAL_END_TIME)
        if interval_start or interval_end:
            start_str = f"{interval_start[0]:02d}:{interval_start[1]:02d}" if interval_start else "00:00"
            end_str = f"{interval_end[0]:02d}:{interval_end[1]:02d}" if interval_end else "23:59"
            log(f"   Time window: {start_str} - {end_str}")
        else:
            log(f"   Time window: 24/7 (no boundaries set)")
    
    if MAX_RUNS_PER_DAY:
        log(f"🔒 Maximum runs per day: {MAX_RUNS_PER_DAY}")
    
    # Initialize browser
    driver = webdriver.Chrome(options=chrome_options)
    wait = WebDriverWait(driver, 25)
    
    # Load processed data
    rows_by_key = load_processed_rows()
    processed_keys = set(rows_by_key.keys())
    log(f"Loaded processed keys: {len(processed_keys)}")
    
    # Initial login
    driver.get(HOME_URL)
    log("A browser window is now open.")
    
    if not wait_for_login():
        log("❌ Login timeout. Exiting.")
        return
    
    try:
        wait.until(EC.element_to_be_clickable((By.LINK_TEXT, "Return to ASAP Classic"))).click()
    except Exception:
        pass
    
    # Set Time Period to "All Time Periods" on the home/default page first
    time.sleep(1)  # Brief pause for page to settle
    ensure_time_period_all_time_periods(timeout=25, on_enrollments_page=False)
    
    # Track total stats across all runs
    total_stats = {
        "total_runs": 0,
        "total_processed": 0,
        "total_verified": 0,
        "total_failed": 0,
    }
    
    # Main scheduling loop
    first_run = True
    
    while True:
        # Run the bot
        if first_run:
            log(f"⏳ Starting first run in {INITIAL_RUN_DELAY_SECONDS} seconds...")
            time.sleep(INITIAL_RUN_DELAY_SECONDS)
            first_run = False
        
        try:
            # Reload processed data (in case it was modified externally)
            rows_by_key = load_processed_rows()
            processed_keys = set(rows_by_key.keys())
            
            run_stats = run_single_pass(rows_by_key, processed_keys)
            
            # Update totals
            total_stats["total_runs"] += 1
            total_stats["total_processed"] += run_stats["processed"]
            total_stats["total_verified"] += run_stats["verified"]
            total_stats["total_failed"] += run_stats["failed_cards"]
            
            increment_daily_run_count()
            
            log(f"\n📊 CUMULATIVE TOTALS (after {total_stats['total_runs']} runs):")
            log(f"   Total processed: {total_stats['total_processed']}")
            log(f"   Total verified: {total_stats['total_verified']}")
            log(f"   Unique students visited: {len(ALL_UNIQUE_STUDENTS_VISITED)}")
            log(f"   Total failed: {total_stats['total_failed']}")
            log(f"   Runs today: {RUNS_TODAY}")
            
        except Exception as e:
            log_exception("run_single_pass", e)
            log("⚠️ Run failed with error. Will attempt next scheduled run.")
        
        # Determine next run time
        if not ENABLE_SCHEDULING or (not use_interval and not use_scheduled):
            log("\n" + "="*60)
            log("ℹ️ Single run complete (scheduling disabled). Exiting.")
            log("="*60)
            break
        
        # Check daily limit BEFORE telling user bot will continue
        if not check_daily_run_limit():
            log(f"\n{'='*60}")
            log(f"✅ Run #{CURRENT_RUN_NUMBER} complete.")
            log(f"🛑 Daily run limit ({MAX_RUNS_PER_DAY}) reached for today.")
            log(f"{'='*60}")
            
            # Calculate next run time for tomorrow
            if use_scheduled and scheduled_times_parsed:
                # Wait until first scheduled time tomorrow
                hour, minute = scheduled_times_parsed[0]
                tomorrow = datetime.now().date() + timedelta(days=1)
                next_run = datetime.combine(tomorrow, datetime.min.time().replace(hour=hour, minute=minute))
                log(f"⏰ Next run: tomorrow at {hour:02d}:{minute:02d}")
            elif use_interval:
                # Wait until interval window opens tomorrow
                next_run = get_next_interval_window_start(interval_start)
                if interval_start:
                    log(f"⏰ Next run: tomorrow at {interval_start[0]:02d}:{interval_start[1]:02d}")
                else:
                    log(f"⏰ Next run: tomorrow at midnight")
            else:
                # Fallback - shouldn't happen
                tomorrow = (datetime.now() + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                next_run = tomorrow
                log(f"⏰ Next run: tomorrow at midnight")
            
            wait_seconds = (next_run - datetime.now()).total_seconds()
            if wait_seconds < 0:
                wait_seconds = 0
            
            log(f"⏳ Sleeping for {format_wait_time(wait_seconds)}...")
            log(f"(Press Ctrl+C to stop the scheduler)")
            time.sleep(wait_seconds)
            continue
        
        if use_interval:
            next_run = get_next_interval_time(RUN_INTERVAL_MINUTES, interval_start, interval_end)
        else:
            next_run = get_next_scheduled_time(scheduled_times_parsed)
        
        if next_run is None:
            log("⚠️ Could not determine next run time. Exiting.")
            break
        
        wait_seconds = (next_run - datetime.now()).total_seconds()
        if wait_seconds < 0:
            wait_seconds = 0
        
        log(f"\n{'='*60}")
        log(f"✅ Run #{CURRENT_RUN_NUMBER} complete. Bot will continue running.")
        log(f"⏰ Next run scheduled for: {next_run.strftime('%Y-%m-%d %H:%M:%S')}")
        log(f"⏳ Waiting {format_wait_time(wait_seconds)}...")
        log(f"{'='*60}")
        log(f"(Press Ctrl+C to stop the scheduler)")
        
        # Sleep until next run (check periodically for keyboard interrupt)
        sleep_interval = 60  # Check every minute
        while wait_seconds > 0:
            sleep_time = min(sleep_interval, wait_seconds)
            time.sleep(sleep_time)
            wait_seconds -= sleep_time
            
            # Show countdown every 10 minutes
            if wait_seconds > 0 and int(wait_seconds) % 600 < sleep_interval:
                log(f"   ... {format_wait_time(wait_seconds)} remaining until next run")
    
    log("\n===== FINAL SUMMARY =====")
    log(f"Total runs completed: {total_stats['total_runs']}")
    log(f"Total processed (goals changed): {total_stats['total_processed']}")
    log(f"Total verified (no changes): {total_stats['total_verified']}")
    log(f"Unique students visited: {len(ALL_UNIQUE_STUDENTS_VISITED)}")
    log(f"Total failed cards: {total_stats['total_failed']}")
    log("===== ASAP BOT END =====")
    
    if not KEEP_BROWSER_OPEN:
        try:
            driver.quit()
        except Exception:
            pass
    
    input("Press ENTER to exit...")



# ===========================================================================
# PART 2: THE WINDOW
# ===========================================================================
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


def load_bot_module(path=None):
    """The bot (PART 1) lives in this same file, so its 'module' is this module."""
    return sys.modules[__name__]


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
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            pass

    def load_defaults_from_module(self, quiet=False):
        """First time (nothing saved), fill the window from the bot script's own settings."""
        if self.saved.get("start_page") is not None:
            return
        try:
            m = load_bot_module()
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
        if not (self.worker and self.worker.is_alive()):
            self.worker = Worker(None, self.log, self.statq.put, self.cmds, self.stop)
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
