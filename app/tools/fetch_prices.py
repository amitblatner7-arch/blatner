# -*- coding: utf-8 -*-
"""
צינור ייבוא מחירים אמיתיים — BLATNER  (מחירי סניף פיזי, רשמי)
==============================================================
מושך את קבצי שקיפות המחירים הרשמיים (חוק המזון) עבור הסניפים המדויקים:
  - ויקטורי, סניף צמח
  - יוחננוף, סניף אשדות יעקב / פארק אדיסון
ומעדכן את טבלת products ב-Supabase.

משתני סביבה (GitHub Secrets):
  SUPABASE_URL, SUPABASE_SERVICE_KEY   — חובה
  VICTORY_STORE_ID, YOHANANOF_STORE_ID — אופציונלי (מזהה חנות מדויק, אם נדע)

מדפיס אבחון עשיר בכל הרצה כדי לאמת דיוק.

לפני כתיבה כל רשת עוברת בדיקת סבירות (price_guard.py). רשת שנכשלה לא נכתבת,
הרשת השנייה ממשיכה, והריצה מסתיימת בשגיאה כדי ש-GitHub ישלח התראה.
"""
import math
import os
import re
import sys
import time
import gzip
import glob
import json
import shutil
import xml.etree.ElementTree as ET

import requests
from il_supermarket_scarper import ScarpingTask
# הנתיב utils.file_types נעלם בגרסה 1.0.13. הייבוא מ-utils קיים לפניה ואחריה.
from il_supermarket_scarper.utils import FileTypesFilters

# ניקוי כל רווח מהמפתח, לא רק בקצוות. Supabase מציג את המפתח שבור לשתי
# שורות, וההעתקה ממנו מכניסה ירידת שורה לאמצע הערך. requests נופל על זה
# עם InvalidHeader עוד לפני שהבקשה יוצאת.
SUPABASE_URL = "".join(os.environ["SUPABASE_URL"].split()).rstrip("/")
SERVICE_KEY = "".join(os.environ["SUPABASE_SERVICE_KEY"].split())

WANT = [FileTypesFilters.STORE_FILE.name,
        FileTypesFilters.PRICE_FULL_FILE.name,
        FileTypesFilters.PROMO_FULL_FILE.name]

# לכל רשת: שמות ה-scraper (מחרוזות!), רמזים לזיהוי הסניף, מזהה-חנות אופציונלי מ-env,
# ו-file_types: אילו סוגי קבצים לבקש. None = כל הסוגים (בלי סינון מוקדם — למקור החדש של ויקטורי).
CHAINS = {
    "victory": {
        "scrapers": ["VICTORY_NEW_SOURCE"],
        "hints": ["צמח"],
        "store_id_env": "VICTORY_STORE_ID",
        "file_types": None,   # בלי סינון מוקדם — ה-API של laibcatalog מפיל הכל אחרת
        "col": "victory",
    },
    "yohananof": {
        "scrapers": ["YOHANANOF"],
        "hints": ["אדיסון", "אשדות"],
        "store_id_env": "YOHANANOF_STORE_ID",
        "file_types": WANT,
        "col": "yohananof",
    },
}

# כללי הסיווג יושבים במודול נפרד ומשותף — ראו dept_rules.py.
from dept_rules import guess_dept
from product_names import clean_name
import sales
import price_guard
from price_guard import normal_id


class Rejected(Exception):
    """הנתונים של הרשת לא אמינים, ולכן לא נכתבים."""


def open_xml(path):
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rb") as f:
                return ET.parse(f)
        return ET.parse(path)
    except Exception as e:
        print(f"  ! failed to parse {os.path.basename(path)}: {e}")
        return None


def txt(el, *tags):
    for t in tags:
        v = el.findtext(t)
        if v:
            return v.strip()
    return ""


# ניקוי השמות יושב במודול משותף — ראו product_names.py.
def scrape(scraper_names, base, file_types):
    """מוריד קבצים לרשת. מנסה כל scraper. file_types=None → כל הסוגים (בלי סינון)."""
    for name in scraper_names:
        try:
            kwargs = {
                "enabled_scrapers": [name],
                "output_configuration": {"output_mode": "disk", "base_storage_path": base},
            }
            if file_types is not None:
                kwargs["files_types"] = file_types
            task = ScarpingTask(**kwargs)
            task.start()
            task.join()
        except Exception as e:
            print(f"  scraper {name} error: {e}")
    files = glob.glob(f"{base}/**/*", recursive=True)
    files = [f for f in files if os.path.isfile(f)]
    return files


def root_field(tree, *names):
    """שדה מראש הקובץ (מזהה רשת או סניף), בלי תלות באותיות גדולות."""
    want = {n.lower() for n in names}
    for el in tree.iter():
        if el.tag in ("Item", "Promotion", "Store"):
            break
        if el.tag.lower() in want and el.text:
            return el.text.strip()
    return ""


def find_store(files, hints, forced_id):
    """מפרסר קבצי סניפים, מחזיר (store_id, description, all_stores)."""
    stores = {}
    for p in files:
        if not re.search(r"store", os.path.basename(p), re.I):
            continue
        t = open_xml(p)
        if t is None:
            continue
        for st in t.iter("Store"):
            sid = txt(st, "StoreId", "StoreID", "STOREID")
            nm = txt(st, "StoreName")
            city = txt(st, "City")
            addr = txt(st, "Address")
            if sid:
                stores[normal_id(sid)] = f"{nm} | {city} | {addr}"
    if forced_id:
        key = normal_id(forced_id)
        return key, stores.get(key, "(env id)"), stores
    for hint in hints:
        hits = [sid for sid, desc in stores.items() if hint in desc]
        if len(hits) == 1:
            return hits[0], stores[hits[0]], stores
        if hits:
            # עדיף לעצור מאשר לבחור סניף באקראי ולהציג מחירים של עיר אחרת
            raise Rejected(f"כמה סניפים מתאימים ל'{hint}': "
                           + "; ".join(f"{h}={stores[h]}" for h in hits) + ". צריך לקבוע מזהה סניף.")
    return None, None, stores


def newest(files, kind, store_id):
    """
    הקובץ החדש ביותר של הסניף, בהשוואת מזהה מדויקת.
    קודם נבדק אם המזהה "מופיע בשם הקובץ", וסניף 9 תפס גם את 019 ואת התאריך.
    מחזיר (עץ, זמן ההפקה) או (None, None).
    """
    found = []
    for p in files:
        bn = os.path.basename(p)
        if re.match(rf"{kind}\D*full", bn, re.I):
            found.append((price_guard.file_time(bn), p))
    epoch = price_guard.datetime.min.replace(tzinfo=price_guard.timezone.utc)
    for when, p in sorted(found, key=lambda x: x[0] or epoch, reverse=True):
        # השם מסנן מהר, והמזהה שבתוך הקובץ הוא הקובע
        parts = [normal_id(x) for x in re.split(r"[-.]", os.path.basename(p))[1:]]
        if store_id not in parts:
            continue
        t = open_xml(p)
        if t is None:
            continue
        inside = root_field(t, "StoreId")
        if inside and normal_id(inside) != store_id:
            continue
        return t, when
    return None, None


def parse_prices(files, store_id):
    """מחזיר (מחירים, מבצעים, זמן ההפקה של קובץ המחירים)."""
    prices, promos = {}, {}
    sid = normal_id(store_id)
    tree, source_time = newest(files, "price", sid)
    if tree is not None:
        for item in tree.iter("Item"):
            bc = txt(item, "ItemCode")
            nm = clean_name(txt(item, "ItemName", "ItemNm"))
            try:
                pr = float(txt(item, "ItemPrice") or 0)
            except ValueError:
                pr = 0
            if bc and nm and pr > 0 and math.isfinite(pr):
                prices[bc] = {"name": nm, "price": pr}
    tree, _ = newest(files, "promo", sid)
    if tree is not None:
        for pr in tree.iter("Promotion"):
            d = txt(pr, "PromotionDescription")
            if d:
                for it in pr.iter("ItemCode"):
                    if it.text:
                        promos[it.text.strip()] = d
    return prices, promos, source_time


def fetch_chain(key):
    """מחזיר (מחירים, מבצעים, זמן ההפקה, מזהה הסניף)."""
    cfg = CHAINS[key]
    base = f"dumps_{key}"
    print(f"\n=== {key} ===")
    # נקי לפני כל ריצה: קבצים ישנים ממלאים את הדיסק, וקובץ המעקב של הספרייה גורם לדלג על הורדה
    shutil.rmtree(base, ignore_errors=True)
    status = os.path.join("dumps", "status", f"{key}.json")
    if os.path.exists(status):
        os.remove(status)
    files = scrape(cfg["scrapers"], base, cfg.get("file_types", WANT))
    print(f"downloaded {len(files)} files")
    for f in files[:6]:
        print(f"  file sample: {os.path.basename(f)}")
    forced = os.environ.get(cfg["store_id_env"], "").strip()
    sid, desc, all_stores = find_store(files, cfg["hints"], forced)
    if not sid:
        print(f"    {len(all_stores)} סניפים זמינים — דוגמאות:")
        for k, v in list(all_stores.items())[:40]:
            print(f"      store_id={k}  {v}")
        raise Rejected(f"הסניף לא נמצא לפי הרמזים {cfg['hints']}")
    print(f"סניף נבחר: store_id={sid}  {desc}")
    prices, promos, source_time = parse_prices(files, sid)
    shutil.rmtree(base, ignore_errors=True)
    print(f"נמשכו {len(prices)} מוצרים, {len(promos)} מבצעים, קובץ הרשת מ-{source_time}")
    for probe in ["אבטיח", "חלב", "בננה"]:
        hit = next(((b, d) for b, d in prices.items() if probe in d["name"]), None)
        if hit:
            print(f"  דוגמה [{probe}]: {hit[1]['name']} = {hit[1]['price']}₪")
    return prices, promos, source_time, sid


def post(url, headers, rows):
    """שליחה עם שני ניסיונות חוזרים. הכתיבה היא מיזוג לפי ברקוד, ולכן בטוח לחזור עליה."""
    for attempt in range(3):
        try:
            r = requests.post(url, headers=headers, data=json.dumps(rows), timeout=120)
            if r.status_code < 500 or attempt == 2:
                r.raise_for_status()
                return
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise
        time.sleep(5 * (attempt + 1))


def upsert_chain(prices, promos, col, source_date=None):
    """כותב רק את עמודת המחיר של הרשת הזו (col='victory' או 'yohananof').
    עמודת הרשת השנייה לא נכללת ב-payload → נשמרת כמו שהיא (מיזוג בטוח, בלי דריסה)."""
    # המבצעים ממוזגים ולא נדרסים — ראו sales.py
    def _get(url):
        r = requests.get(url, headers={"apikey": SERVICE_KEY,
                                       "Authorization": f"Bearer {SERVICE_KEY}"}, timeout=60)
        r.raise_for_status()
        return r.json()

    existing = sales.fetch_existing(_get, SUPABASE_URL, prices.keys())
    chain = "victory" if col == "victory" else "yohananof"
    rows = [{
        "barcode": bc, "name": d["name"], "dept": guess_dept(d["name"]),
        col: round(d["price"], 2),
        "sale": sales.merge(existing.get(bc), chain, promos.get(bc)),
        **({f"{col}_date": source_date} if source_date else {}),
    } for bc, d in prices.items()]
    url = f"{SUPABASE_URL}/rest/v1/products"
    headers = {"apikey": SERVICE_KEY, "Authorization": f"Bearer {SERVICE_KEY}",
               "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"}
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        post(url, headers, chunk)
        print(f"  {col}: upserted {i + len(chunk)}/{len(rows)}")


def main():
    # ONLY_CHAIN=victory → רק ויקטורי (להרצה מקומית). ריק → כל הרשתות (GitHub).
    only = os.environ.get("ONLY_CHAIN", "").strip().lower()
    chains = [only] if only in CHAINS else list(CHAINS.keys())
    print(f"רשתות להרצה: {chains}")
    db = price_guard.Db(SUPABASE_URL, SERVICE_KEY)
    failed = []
    for key in chains:
        if not run_chain(key, db):
            failed.append(key)
    if failed:
        print(f"\n!!! נכשל: {failed}. המחירים הקודמים נשארו כמו שהם.")
        sys.exit(1)
    print("done")


def run_chain(key, db):
    """רשת אחת מתחילה ועד סוף. True רק אם הכל נכתב."""
    info = {}
    try:
        prices, promos, source_time, sid = fetch_chain(key)
        info = {"source_time": source_time, "store_id": sid, "item_count": len(prices)}
        problem = price_guard.check_batch(len(prices), source_time, sid, db.history(key))
        if problem:
            raise Rejected(problem)
        # תאריך לפי שעון ישראל, וכל שורה נושאת את שלה: גם אם הכתיבה נקטעת באמצע אין שקר
        date = source_time.astimezone(price_guard.ISRAEL).date().isoformat() if db.ready else None
        if price_guard.dry_run():
            print(f"  {key}: הרצה יבשה, הכול תקין ({len(prices)} מוצרים, קובץ הרשת מ-{source_time:%d.%m.%Y}). שום דבר לא נכתב.")
            return True
        upsert_chain(prices, promos, CHAINS[key]["col"], date)
        db.log(key, True, **info)
        return True
    except Exception as e:
        reason = str(e) if isinstance(e, Rejected) else f"{type(e).__name__}: {e}"
        print(f"!!! {key} לא עודכנה: {reason}")
        try:
            if not price_guard.dry_run():
                db.log(key, False, reason=reason[:300], **info)
        except Exception as e2:
            print(f"  גם הרישום ליומן נכשל: {e2}")
        return False


if __name__ == "__main__":
    main()
