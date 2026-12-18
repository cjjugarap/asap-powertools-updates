"""
Course end dates -> Google Sheet.

Reads the class list on https://admin.asapconnected.com/classes (every page) and,
for each course name, finds the END DATE OF ITS LATEST CLASS. Then it either

  * writes a file, course_end_dates.csv (always), and/or
  * fills your Google Sheet: column A = course name, column B = latest end date.

HOW TO USE
  1. python course_end_dates.py
  2. Log into ASAP in the Chrome window that opens. On the Classes page, set the
     filters you want (for example clear Status and Time Period so every class
     shows), then come back here and press Enter.
  3. Open course_end_dates.csv, or look at your sheet.

PASTE-IN / PASTE-OUT (no Google setup)
  Copy column A from your sheet (from A2 down, no header) and paste it into a file
  called course_names.txt next to this script. After the run, column_b.txt holds one
  date per line in the SAME ORDER (blank where a course has no classes) and it is put
  on your clipboard: click B2 in the sheet and paste.

GOOGLE SHEET (optional, one-time setup)
  * pip install gspread
  * Google Cloud -> create a service account -> make a JSON key -> save it next to
    this script as google_key.json.
  * Share your sheet with the service account's email (it ends in
    iam.gserviceaccount.com), as Editor.
  * Put the sheet's address in SHEET_URL below.
  If column A of the sheet already has course names, only column B is filled in
  next to them (matching names, ignoring capitals and extra spaces). Courses in
  column A with no classes in ASAP are left blank. ASAP courses that are not in
  column A are only added at the bottom if you set ADD_MISSING = True.
"""
import csv
import os
import re
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))

CLASSES_URL = "https://admin.asapconnected.com/classes"
PROFILE_DIR = os.path.join(HERE, "chrome_profile_classes")
OUT_CSV = os.path.join(HERE, "course_end_dates.csv")

NAMES_FILE = os.path.join(HERE, "course_names.txt")   # paste column A (from A2 down) here
COLUMN_B_FILE = os.path.join(HERE, "column_b.txt")     # the script writes your column B here
SHEET_URL = ""                 # e.g. "https://docs.google.com/spreadsheets/d/XXXX/edit"
SHEET_TAB = ""                 # tab name; blank = the first tab
KEY_FILE = os.path.join(HERE, "google_key.json")
ADD_MISSING = False            # True = also add ASAP courses that aren't in column A at the bottom
SKIP_STATUSES = {"cancelled"}  # classes with these statuses don't count as "latest class"


def parse_date(text):
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            pass
    return None


def fmt(d):
    return f"{d.month}/{d.day}/{d.year}"


def latest_by_course(rows):
    """rows: dicts with name, status, end_date (text). -> {course name: latest end date}."""
    best = {}
    for r in rows:
        name = " ".join((r.get("name") or "").split())
        if not name or (r.get("status") or "").strip().lower() in SKIP_STATUSES:
            continue
        d = parse_date(r.get("end_date") or "")
        best.setdefault(name, None)
        if d and (best[name] is None or d > best[name]):
            best[name] = d
    return best


# ---------------------------------------------------------------- browser side
HEADERS_JS = ("return Array.from(document.querySelectorAll('kendo-grid .k-grid-header th'))"
              ".map(th => (th.innerText || '').trim());")
ROWS_JS = ("return Array.from(document.querySelectorAll('kendo-grid .k-grid-table tbody tr'))"
           ".map(tr => Array.from(tr.querySelectorAll('td[role=\"gridcell\"]'))"
           ".map(td => (td.innerText || '').trim()));")


def scrape(driver):
    from selenium.webdriver.common.by import By
    titles = [t.lower() for t in driver.execute_script(HEADERS_JS)]
    try:
        i_name, i_end = titles.index("name"), titles.index("end date")
    except ValueError:
        raise SystemExit(f"Could not find the Name / End Date columns. Headers seen: {titles}")
    i_status = titles.index("status") if "status" in titles else None

    def scroll(to_top=False):
        return driver.execute_script(
            "const g = document.querySelector('kendo-grid .k-grid-content'); if (!g) return false;"
            "if (arguments[0]) { g.scrollTop = 0; return true; }"
            "const b = g.scrollTop; g.scrollTop = b + g.clientHeight * 0.8; return g.scrollTop > b;",
            to_top)

    def next_page():
        btn = driver.find_elements(By.XPATH,
                                   "//kendo-datapager//button[@title='Go to the next page']")
        if not btn or "k-state-disabled" in (btn[0].get_attribute("class") or ""):
            return False
        first = driver.execute_script(ROWS_JS)[:1]
        driver.execute_script("arguments[0].click();", btn[0])
        for _ in range(40):
            time.sleep(0.25)
            if driver.execute_script(ROWS_JS)[:1] != first:
                break
        time.sleep(0.4)
        return True

    seen, out, page = set(), [], 1
    scroll(True)
    while True:
        scroll(True)
        time.sleep(0.4)
        while True:
            for cells in driver.execute_script(ROWS_JS):
                if len(cells) <= max(i_name, i_end):
                    continue
                key = tuple(cells[:i_end + 1]) + (page,)
                # same visible row twice on a page = just a re-read after scrolling
                if key in seen:
                    continue
                seen.add(key)
                out.append({"name": cells[i_name], "end_date": cells[i_end],
                            "status": cells[i_status] if i_status is not None else ""})
            if not scroll():
                break
        print(f"  page {page}: {len(out)} classes so far")
        if not next_page():
            break
        page += 1
    return out


# ---------------------------------------------------------------- outputs
def write_csv(best):
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:   # -sig: Excel shows accents right
        w = csv.writer(f)
        w.writerow(["course", "latest_end_date"])
        for name in sorted(best, key=str.lower):
            w.writerow([name, fmt(best[name]) if best[name] else ""])
    print(f"Wrote {OUT_CSV} ({len(best)} courses)")


def read_names(path):
    """Column A pasted from Google Sheets (tab-separated, quotes around multi-line cells)."""
    raw = open(path, "rb").read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:          # saved by an older Windows editor (accents would break)
        text = raw.decode("cp1252")
    names = [(row[0] if row else "") for row in csv.reader(text.splitlines(True), delimiter="\t")]
    if names and names[0].strip().lower() == "name":   # header row pasted by mistake: skip it
        names = names[1:]
    return names


def write_column_b(best, names):
    """One date per name, in the same order, blank where the course has no classes."""
    lookup = {" ".join(n.split()).lower(): d for n, d in best.items()}
    lines = []
    for n in names:
        d = lookup.get(" ".join(n.split()).lower())
        lines.append(fmt(d) if d else "")
    text = "\n".join(lines)
    with open(COLUMN_B_FILE, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    filled = sum(1 for x in lines if x)
    print(f"Wrote {COLUMN_B_FILE}: {filled} of {len(names)} courses have a date.")
    try:  # also put it on the clipboard, ready to paste into B2
        import tkinter as tk
        r = tk.Tk(); r.withdraw(); r.clipboard_clear(); r.clipboard_append(text); r.update(); r.destroy()
        print("It is also on your clipboard: click cell B2 in the sheet and paste.")
    except Exception:
        print("Open that file, select all, copy, and paste into cell B2 of the sheet.")
    nf = [n for n in names if n.strip() and " ".join(n.split()).lower() not in lookup]
    if nf:
        print(f"{len(nf)} names had no classes (or no matching name) in ASAP, left blank:")
        for n in nf:
            print("   ", " ".join(n.split()))


def update_sheet(best):
    try:
        import gspread
    except ImportError:
        print("gspread is not installed (pip install gspread), so the sheet was not updated.")
        return
    gc = gspread.service_account(filename=KEY_FILE)
    book = gc.open_by_url(SHEET_URL)
    ws = book.worksheet(SHEET_TAB) if SHEET_TAB else book.sheet1
    col_a = ws.col_values(1)
    lookup = {" ".join(n.split()).lower(): n for n in best}
    cells, used = [], set()
    for row, name in enumerate(col_a, 1):
        key = " ".join(name.split()).lower()
        if key in lookup:
            d = best[lookup[key]]
            cells.append({"range": f"B{row}", "values": [[fmt(d) if d else ""]]})
            used.add(key)
    missing = [n for k, n in lookup.items() if k not in used]
    start = len(col_a) + 1
    for i, n in enumerate(sorted(missing, key=str.lower) if ADD_MISSING else []):
        cells.append({"range": f"A{start + i}:B{start + i}",
                      "values": [[n, fmt(best[n]) if best[n] else ""]]})
    if cells:
        ws.batch_update(cells, value_input_option="USER_ENTERED")
    print(f"Sheet updated: {len(used)} rows filled in column B"
          + (f", {len(missing)} new courses added." if ADD_MISSING else
             f" ({len(missing)} ASAP courses are not in column A and were not added)."))
    unmatched = [n for n in col_a if " ".join(n.split()).lower() not in lookup and n.strip()]
    if unmatched:
        print("In column A but not found in ASAP (left blank):", "; ".join(unmatched))


def main():
    from selenium import webdriver
    opts = webdriver.ChromeOptions()
    opts.add_argument(f"--user-data-dir={PROFILE_DIR}")
    opts.add_argument("--start-maximized")
    driver = webdriver.Chrome(options=opts)
    try:
        driver.get(CLASSES_URL)
        input("Log in if needed, set the filters you want on the Classes page, then press Enter... ")
        rows = scrape(driver)
    finally:
        driver.quit()
    best = latest_by_course(rows)
    print(f"{len(rows)} classes -> {len(best)} courses")
    write_csv(best)
    if os.path.exists(NAMES_FILE):
        write_column_b(best, read_names(NAMES_FILE))
    if SHEET_URL:
        update_sheet(best)
    else:
        print("SHEET_URL is blank, so only the CSV was written.")


if __name__ == "__main__":
    try:
        rc = main()
    except BaseException as e:      # show the problem instead of a window that vanishes
        import traceback
        traceback.print_exc()
        rc = 1
    input("\nDone. Press Enter to close this window... ")
    sys.exit(rc)
