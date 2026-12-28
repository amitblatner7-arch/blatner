# -*- coding: utf-8 -*-
"""
שמירה על אמינות המחירים, מקור אמת יחיד לשני הצינורות.

שתי אחריות:
1. לדעת מתי הרשת הפיקה את הקובץ, ולא מתי אנחנו משכנו אותו.
2. לא לתת לנתון חשוד להיכתב. בדיקה שנכשלת משאירה את המחירים הקודמים,
   שיסומנו באתר כישנים כשיעברו 48 שעות.

שימוש מצינור (גם victory_local.py):
    db = Db(SUPABASE_URL, SERVICE_KEY)
    problem = check_batch(count, source_time, store_id, db.history("victory"))
    if problem: db.log("victory", False, ..., reason=problem)
    else:       כותבים, כולל victory_date, ורק בסוף db.log("victory", True, ...)
"""
import os
import re
import statistics
from datetime import datetime, timedelta, timezone

import requests

MAX_SOURCE_AGE = timedelta(hours=48)
MIN_HISTORY = 5

try:
    from zoneinfo import ZoneInfo
    ISRAEL = ZoneInfo("Asia/Jerusalem")
except Exception:  # Windows בלי חבילת tzdata. טעות אפשרית של שעה, לא יותר
    ISRAEL = timezone(timedelta(hours=2))

# 202612270300 , 20261227030500 , 20261227-0300 , 20261227-030500
_STAMP = re.compile(r"(?<!\d)(20\d{6})-?(\d{4})(?:\d{2})?(?!\d)")


def file_time(filename):
    """זמן ההפקה מתוך שם הקובץ, למשל PriceFull7290875100001-009-202601121522."""
    for day, clock in _STAMP.findall(filename):
        try:
            return datetime.strptime(day + clock, "%Y%m%d%H%M").replace(tzinfo=ISRAEL)
        except ValueError:
            continue
    return None


def normal_id(store_id):
    """009 ו-9 הם אותו סניף."""
    s = str(store_id or "").strip()
    return s.lstrip("0") or s


def lowest_reasonable(counts):
    """
    כמה מוצרים לפחות סביר לקבל, לפי הריצות המוצלחות הקודמות של הרשת.
    חציון פחות חמש סטיות אופייניות, ולא פחות מ-10% מרווח גם כשהמספר יציב מאוד.
    עד שמצטברות חמש ריצות הסף הוא חצי מהריצה האחרונה.
    """
    if not counts:
        return 1
    if len(counts) < MIN_HISTORY:
        return counts[0] / 2
    mid = statistics.median(counts)
    spread = statistics.median(abs(c - mid) for c in counts)
    return mid - max(5 * spread, mid * 0.1)


def check_batch(count, source_time, store_id, history, now=None):
    """מחזיר None כשמותר לכתוב, אחרת סיבה קריאה. history: ריצות מוצלחות, מהחדשה לישנה."""
    now = now or datetime.now(timezone.utc)
    if not count:
        return "לא התקבלו מוצרים"
    if source_time is None:
        return "לא ידוע מתי הרשת הפיקה את הקובץ"
    if now - source_time > MAX_SOURCE_AGE:
        return f"קובץ הרשת ישן: {source_time:%d.%m.%Y %H:%M}"
    if source_time - now > timedelta(hours=3):
        return f"תאריך הקובץ בעתיד: {source_time:%d.%m.%Y %H:%M}"
    if history:
        last = history[0]
        if last.get("store_id") and normal_id(last["store_id"]) != normal_id(store_id):
            return f"הסניף השתנה: {last['store_id']} היה, {store_id} עכשיו"
        if last.get("source_time") and source_time < datetime.fromisoformat(last["source_time"]):
            return "הקובץ ישן מזה שכבר נכתב"
        floor = lowest_reasonable([h["item_count"] for h in history if h.get("item_count")])
        if count < floor:
            return f"ירידה חריגה: {count} מוצרים, המינימום הסביר {round(floor)}"
    return None


def dry_run():
    """הרצה יבשה: מורידים ובודקים, ושום דבר לא נכתב למסד, גם לא ליומן."""
    return os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true")


class Db:
    """גישה ליומן הריצות. כל עוד קובץ השינוי ב-sql/ לא הורץ, ready=False ואין תאריכים."""

    def __init__(self, url, key):
        self.url = f"{url}/rest/v1/price_runs"
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        r = requests.get(self.url, params={"select": "id", "limit": 1}, headers=self.headers, timeout=60)
        self.ready = r.status_code != 404
        if self.ready:
            r.raise_for_status()
        else:
            print("!!! טבלת price_runs לא קיימת. המחירים ייכתבו בלי תאריך, והאתר יציג 'לא ידוע'.")

    def history(self, chain):
        if not self.ready:
            return []
        r = requests.get(self.url, headers=self.headers, timeout=60, params={
            "select": "source_time,store_id,item_count", "chain": f"eq.{chain}", "ok": "eq.true",
            "order": "source_time.desc", "limit": 14})
        r.raise_for_status()
        return r.json()

    def log(self, chain, ok, source_time=None, store_id=None, item_count=None, reason=None):
        if not self.ready:
            return
        r = requests.post(self.url, headers=self.headers, timeout=60, json={
            "chain": chain, "ok": ok, "store_id": store_id, "item_count": item_count, "reason": reason,
            "source_time": source_time.isoformat() if source_time else None})
        r.raise_for_status()
