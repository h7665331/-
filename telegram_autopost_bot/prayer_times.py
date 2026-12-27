from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import aiohttp

logger = logging.getLogger("prayer_times")

# خريطة أكواد الدول العربية والعالمية الشائعة -> (المدينة، الدولة، المنطقة الزمنية)
PHONE_PREFIX_MAP: list[tuple[str, str, str, str]] = [
    ("20", "Cairo", "Egypt", "Africa/Cairo"),
    ("966", "Riyadh", "Saudi Arabia", "Asia/Riyadh"),
    ("971", "Dubai", "United Arab Emirates", "Asia/Dubai"),
    ("965", "Kuwait City", "Kuwait", "Asia/Kuwait"),
    ("974", "Doha", "Qatar", "Asia/Qatar"),
    ("973", "Manama", "Bahrain", "Asia/Bahrain"),
    ("968", "Muscat", "Oman", "Asia/Muscat"),
    ("962", "Amman", "Jordan", "Asia/Amman"),
    ("970", "Jerusalem", "Palestine", "Asia/Gaza"),
    ("961", "Beirut", "Lebanon", "Asia/Beirut"),
    ("963", "Damascus", "Syria", "Asia/Damascus"),
    ("964", "Baghdad", "Iraq", "Asia/Baghdad"),
    ("967", "Sanaa", "Yemen", "Asia/Aden"),
    ("212", "Casablanca", "Morocco", "Africa/Casablanca"),
    ("213", "Algiers", "Algeria", "Africa/Algiers"),
    ("216", "Tunis", "Tunisia", "Africa/Tunis"),
    ("218", "Tripoli", "Libya", "Africa/Tripoli"),
    ("249", "Khartoum", "Sudan", "Africa/Khartoum"),
    ("90", "Istanbul", "Turkey", "Europe/Istanbul"),
    ("44", "London", "United Kingdom", "Europe/London"),
    ("49", "Berlin", "Germany", "Europe/Berlin"),
    ("33", "Paris", "France", "Europe/Paris"),
    ("1", "New York", "United States", "America/New_York"),
]

# كاش يومي لتقليل الطلبات على API
_CACHE: dict[str, tuple[str, dict[str, str]]] = {}

PRAYER_KEYS = ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha")


def detect_location_from_phone(phone: str) -> tuple[str, str, str]:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    # نرتب الأطول أولاً لتفادي تطابق '1' قبل أكواد أخرى
    for prefix, city, country, tz_name in sorted(
        PHONE_PREFIX_MAP, key=lambda x: len(x[0]), reverse=True
    ):
        if digits.startswith(prefix):
            return city, country, tz_name
    # الافتراضي مصر (القاهرة)
    return "Cairo", "Egypt", "Africa/Cairo"


async def fetch_prayer_times(phone: str) -> tuple[dict[str, str], str]:
    """
    يجلب مواقيت الصلاة اليومية من Aladhan API بناءً على دولة رقم الحساب.
    """
    city, country, tz_name = detect_location_from_phone(phone)
    tz = ZoneInfo(tz_name)
    today_str = datetime.now(tz).strftime("%Y-%m-%d")
    cache_key = f"{country}:{city}"

    cached = _CACHE.get(cache_key)
    if cached and cached[0] == today_str:
        return cached[1], tz_name

    url = "https://api.aladhan.com/v1/timingsByCity"
    params = {"city": city, "country": country, "method": 5}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url, params=params) as resp:
                if resp.status == 200:
                    payload = await resp.json()
                    timings = payload.get("data", {}).get("timings", {})
                    cleaned = {
                        k: timings[k].split(" ")[0]
                        for k in PRAYER_KEYS
                        if k in timings
                    }
                    _CACHE[cache_key] = (today_str, cleaned)
                    return cleaned, tz_name
    except Exception as exc:
        logger.warning("Failed to fetch prayer times for %s/%s: %s", city, country, exc)

    return {}, tz_name


async def get_prayer_pause_remaining(phone: str, pause_minutes: int = 10) -> tuple[int, Optional[str]]:
    """
    يفحص إذا كان الوقت الحالي ضمن نافذة التوقف بعد أحد الأذانات.
    يرجع: (عدد الثواني المتبقية للتوقف أو 0، اسم الصلاة إن وجدت)
    """
    timings, tz_name = await fetch_prayer_times(phone)
    if not timings:
        return 0, None

    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)

    for prayer_name in PRAYER_KEYS:
        time_str = timings.get(prayer_name)
        if not time_str:
            continue
        try:
            hour, minute = map(int, time_str.split(":")[:2])
        except ValueError:
            continue
        adhan_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        pause_end = adhan_dt + timedelta(minutes=pause_minutes)
        if adhan_dt <= now < pause_end:
            remaining = int((pause_end - now).total_seconds())
            return max(1, remaining), prayer_name

    return 0, None
