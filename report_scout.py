#!/usr/bin/env python3
"""Report scout: look at ASAP Classic's Master Reports page and every report page.

It only LOOKS. It opens each report's page, saves the page, and writes down the buttons,
dropdowns, links and table column headers it can see. It does not run or export anything.
Use it to find out how each report is run and downloaded, and what columns the ones
that show a table on screen have.

    python report_scout.py

Steps:
  1. A Chrome window opens. Log into ASAP Classic (the usual way).
  2. Come back to this window and press Enter.
  3. Wait. When it finishes, look in the folder  report_scout_output/  :
       report_scout_summary.csv   one line per report (buttons, dropdowns, columns...)
       all_links_on_ReportList.csv every link found on the Master Reports page
       pages/                     the saved HTML of each page

Send me report_scout_summary.csv and all_links_on_ReportList.csv (they hold no student data).
"""

import csv
import os
import re
import sys
import time
from html.parser import HTMLParser
from urllib.parse import urljoin

BASE = "https://app.asapconnected.com/"
HOME_URL = BASE + "Default.aspx"
REPORT_LIST_URL = BASE + "ReportList.aspx"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report_scout_output")
PAGES = os.path.join(OUT, "pages")
PROFILE_DIR = os.path.join(HERE, "chrome_profile_reports")
MAX_REPORTS = 400  # safety limit


# ---------------------------------------------------------------------------
# Reading a saved page (plain functions, no browser needed)
# ---------------------------------------------------------------------------
class PageReader(HTMLParser):
    """Collects links, buttons, dropdowns and table headers from a page's HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.buttons, self.selects, self.headers = [], [], [], []
        self.title = ""
        self._stack = []          # open tags we care about
        self._text = []
        self._skip = 0            # inside <script>/<style>
        self._in_title = False
        self._ignore_depth = 0    # inside the left menu (#side-a)
        self._depth = 0
        self._side_depth = None
        self._cur_link = None
        self._cur_th = None
        self._cur_button = None
        self._cur_select = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self._depth += 1
        if a.get("id") == "side-a" and self._side_depth is None:
            self._side_depth = self._depth
        in_menu = self._side_depth is not None
        if tag in ("script", "style"):
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if in_menu:
            return
        if tag == "a":
            self._cur_link = {"id": a.get("id", ""), "href": a.get("href", ""),
                              "onclick": a.get("onclick", ""), "text": ""}
        elif tag == "th":
            self._cur_th = ""
        elif tag == "input" and a.get("type", "").lower() in ("button", "submit", "image", "reset"):
            self.buttons.append({"id": a.get("id", ""), "kind": "input:" + a.get("type", "").lower(),
                                 "label": a.get("value") or a.get("alt") or a.get("title") or a.get("name", "")})
        elif tag == "button":
            self._cur_button = {"id": a.get("id", ""), "kind": "button", "label": ""}
        elif tag == "select":
            self._cur_select = {"id": a.get("id") or a.get("name", ""), "options": []}
        elif tag == "option" and self._cur_select is not None:
            self._cur_select["options"].append("")

    def handle_endtag(self, tag):
        in_menu = self._side_depth is not None
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if not in_menu:
            if tag == "a" and self._cur_link is not None:
                self._cur_link["text"] = " ".join(self._cur_link["text"].split())
                self.links.append(self._cur_link)
                self._cur_link = None
            elif tag == "th" and self._cur_th is not None:
                t = " ".join(self._cur_th.split())
                if t:
                    self.headers.append(t)
                self._cur_th = None
            elif tag == "button" and self._cur_button is not None:
                self._cur_button["label"] = " ".join(self._cur_button["label"].split())
                self.buttons.append(self._cur_button)
                self._cur_button = None
            elif tag == "select" and self._cur_select is not None:
                self.selects.append(self._cur_select)
                self._cur_select = None
        if self._side_depth is not None and self._depth == self._side_depth:
            self._side_depth = None
        self._depth -= 1

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
        if self._side_depth is not None:
            return
        if self._cur_link is not None:
            self._cur_link["text"] += data
        if self._cur_th is not None:
            self._cur_th += data
        if self._cur_button is not None:
            self._cur_button["label"] += data
        if self._cur_select is not None and self._cur_select["options"]:
            self._cur_select["options"][-1] += data


def read_page(html):
    p = PageReader()
    try:
        p.feed(html)
    except Exception:
        pass
    p.title = " ".join(p.title.split())
    for s in p.selects:
        s["options"] = [" ".join(o.split()) for o in s["options"]]
    return p


def popup_url(onclick):
    """myPopUp( 'https://...') -> the address."""
    m = re.search(r"(?:myPopUp|window\.open)\(\s*['\"]([^'\"]+)['\"]", onclick or "")
    return m.group(1) if m else ""


def looks_like_report(link):
    """True for links on the Master Reports page that probably open a report."""
    href, onclick, text = link["href"], link["onclick"], link["text"]
    if not text:
        return False
    if popup_url(onclick):
        return True
    h = href.lower()
    if h.startswith("javascript") or h.startswith("#") or not h:
        return False
    return "report" in h or "/reports/" in h or "customquery" in h


def report_target(link):
    u = popup_url(link["onclick"]) or link["href"]
    return urljoin(BASE, u) if u else ""


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")[:60] or "page"


def describe(page):
    """One line each for the summary file."""
    btn = "; ".join(f"{b['label']} [{b['id'] or b['kind']}]" for b in page.buttons if b["label"])
    sel = "; ".join(f"{s['id']}: " + ", ".join(o for o in s["options"][:6] if o)
                    + (" ..." if len(s["options"]) > 6 else "") for s in page.selects)
    exp = "; ".join(l["text"] for l in page.links
                    if re.search(r"excel|export|csv|download|pdf|xls", l["text"] + l["id"] + l["href"], re.I))
    return btn, sel, exp


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
def make_driver():
    from selenium import webdriver
    opts = webdriver.ChromeOptions()
    opts.add_argument(f"--user-data-dir={PROFILE_DIR}")
    opts.add_argument("--start-maximized")
    return webdriver.Chrome(options=opts)


def open_master_reports(driver):
    """Click the 'Master Reports' link (it sits in the collapsed 'View Reports' menu)."""
    for how, sel in (("id", "ctl25_lnkMasterRoster"), ("link text", "Master Reports"),
                     ("partial link text", "Master Reports")):
        try:
            els = driver.find_elements(how, sel)
        except Exception:
            els = []
        for el in els:
            try:
                driver.execute_script("arguments[0].click();", el)   # works even if the menu is folded
                time.sleep(2)
                if "ReportList" in driver.current_url:
                    return True
            except Exception:
                continue
    return "ReportList" in driver.current_url


def main():
    os.makedirs(PAGES, exist_ok=True)
    print("Opening Chrome...")
    driver = make_driver()
    try:
        driver.get(HOME_URL)
        input("Log into ASAP Classic in the Chrome window, then press Enter here... ")

        # 1. Master Reports page: click "Master Reports" in the left menu, like you do
        driver.get(HOME_URL)
        time.sleep(2)
        if not open_master_reports(driver):
            print("Could not click 'Master Reports'; opening its address directly instead.")
            driver.get(REPORT_LIST_URL)
        time.sleep(3)
        html = driver.page_source
        with open(os.path.join(PAGES, "ReportList.html"), "w", encoding="utf-8") as fh:
            fh.write(html)
        lst = read_page(html)
        print(f"Master Reports page: {len(lst.links)} links, {len(lst.headers)} column headers, "
              f"{len(lst.buttons)} buttons.")
        with open(os.path.join(OUT, "all_links_on_ReportList.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["text", "href", "onclick", "id", "looks_like_report"])
            for l in lst.links:
                w.writerow([l["text"], l["href"], l["onclick"], l["id"], "yes" if looks_like_report(l) else ""])

        # 2. Every report we can find (this page's list, plus your favorites in the left menu)
        targets, seen = [], set()
        for l in lst.links:
            if looks_like_report(l):
                u = report_target(l)
                if u and u.lower() not in seen:
                    seen.add(u.lower())
                    targets.append((l["text"], u))
        # also the left-menu favorites, which open as popups
        for a in driver.find_elements("css selector", "#side-a a[onclick*='myPopUp']"):
            u = popup_url(a.get_attribute("onclick"))
            if u and u.lower() not in seen:
                seen.add(u.lower())
                targets.append(((a.text or "").strip() or u, u))
        # the full catalog of extra queries (QuerySubscribe.aspx). Only the "Click to Preview"
        # links are used; the "Order This Report" buttons are never touched.
        try:
            driver.get(urljoin(BASE, "QuerySubscribe.aspx"))
            time.sleep(3)
            with open(os.path.join(PAGES, "QuerySubscribe.html"), "w", encoding="utf-8") as fh:
                fh.write(driver.page_source)
            added = 0
            for a in driver.find_elements("css selector", "a[href*='action=preview']"):
                u = urljoin(BASE, a.get_attribute("href") or "")
                if not u or u.lower() in seen:
                    continue
                try:
                    title = a.find_element("xpath", "./ancestor::table[1]//b").text.strip()
                except Exception:
                    title = ""
                seen.add(u.lower())
                targets.append((f"[catalog] {title or u}", u))
                added += 1
            print(f"Catalog page: added {added} extra queries.")
        except Exception as e:
            print(f"Could not read the catalog page: {e}")
        targets = targets[:MAX_REPORTS]
        print(f"Found {len(targets)} reports to look at.")

        rows = []
        for n, (name, url) in enumerate(targets, 1):
            print(f"[{n}/{len(targets)}] {name}")
            row = {"name": name, "url": url, "title": "", "buttons": "", "dropdowns": "",
                   "export_links": "", "column_headers": "", "saved_page": "", "problem": ""}
            try:
                driver.get(url)
                time.sleep(2.5)
                html = driver.page_source
                fname = f"{n:03d}_{safe_name(name)}.html"
                with open(os.path.join(PAGES, fname), "w", encoding="utf-8") as fh:
                    fh.write(html)
                pg = read_page(html)
                btn, sel, exp = describe(pg)
                row.update(title=pg.title, buttons=btn, dropdowns=sel, export_links=exp,
                           column_headers=" | ".join(pg.headers), saved_page=fname)
                if "login" in driver.current_url.lower() or "signin" in driver.current_url.lower():
                    row["problem"] = "sent to the login page (session expired?)"
            except Exception as e:
                row["problem"] = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
            rows.append(row)

        with open(os.path.join(OUT, "report_scout_summary.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["name"])
            w.writeheader()
            w.writerows(rows)
        print(f"\nDone. Look in: {OUT}")
        print("Send me report_scout_summary.csv and all_links_on_ReportList.csv.")
    finally:
        input("Press Enter to close Chrome... ")
        driver.quit()


if __name__ == "__main__":
    sys.exit(main())
