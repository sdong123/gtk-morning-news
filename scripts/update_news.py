#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GTK 아침뉴스(GitHub Pages) 자동 갱신 스크립트.

매일 아침 07:15 KST에 GitHub Actions에서 실행되어 아래를 한 번에 갱신합니다.

  1) Open-Meteo 무료 API(키 불필요)에서 서울 답십리동 날씨·대기질을 받아옵니다.
     - 날씨: https://api.open-meteo.com/v1/forecast
     - 대기질: https://air-quality-api.open-meteo.com/v1/air-quality
  2) 국내(연합뉴스 RSS, 실패 시 SBS/경향신문 RSS) 6건,
     해외(BBC · NYT · WSJ · FT 공식 RSS 각 2건 = 8건)를 골라옵니다.
     피드 하나가 실패해도 나머지 피드로 계속 진행합니다.
  3) edge-tts로 weather-briefing.mp3 / news-briefing.mp3를 새로 만듭니다.
  4) index.html의 AUTO 마커 사이 값을 새 데이터로 바꿉니다.

사용 예:
    python scripts/update_news.py             # 실제 갱신 (음성 포함)
    python scripts/update_news.py --dry-run   # 네트워크 조회만, 파일은 쓰지 않음
    python scripts/update_news.py --skip-tts  # 기존 MP3 유지(HTML·기사만 갱신)
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import requests

# ---------------------------------------------------------------------------
# 기본 설정
# ---------------------------------------------------------------------------
KST = ZoneInfo("Asia/Seoul")
ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "index.html"
WEATHER_MP3 = ROOT / "weather-briefing.mp3"
NEWS_MP3 = ROOT / "news-briefing.mp3"

LAT = 37.5675
LON = 127.0600
LOC_NAME = "답십리동"
DISTRICT = "서울 동대문구"

TTS_VOICE = "ko-KR-SunHiNeural"
HTTP_TIMEOUT = 20
HTTP_ATTEMPTS = 3

# 요청 주체를 알 수 있게 하는 일반적인 User-Agent (특정 서비스 이름을 쓰지 않음)
USER_AGENT = "gtk-morning-news-updater/1.0 (+https://sdong123.github.io/gtk-morning-news/)"

WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


class UpdateError(Exception):
    """사람이 읽고 바로 이해할 수 있는 오류."""


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------
def rint(x) -> int:
    """반올림(0.5는 0에서 먼 쪽으로)."""
    x = float(x)
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def fmt_hm(iso: str) -> str:
    """'2027-01-01T07:46' -> '07:46'."""
    return datetime.fromisoformat(iso).strftime("%H:%M")


def fmt_md_week(d: date) -> str:
    """date -> '1/2 토'."""
    return f"{d.month}/{d.day} {WEEKDAYS[d.weekday()]}"


def fmt_md_week_long(d: date) -> str:
    """date -> '1월 2일 토요일'."""
    return f"{d.month}월 {d.day}일 {WEEKDAYS[d.weekday()]}요일"


def fmt_mmss(sec: float) -> str:
    """초 -> 'm:ss' (index.html의 fmtTime과 같은 형식)."""
    if not sec or sec < 0:
        sec = 0
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def shorten(text: str, limit: int = 200) -> str:
    """긴 요약을 문장/단어 경계에서 limit자 안팎으로 줄인다."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "다. ", "! ", "? "):
        idx = cut.rfind(sep)
        if idx >= int(limit * 0.55):
            return cut[: idx + len(sep)].strip()
    sp = cut.rfind(" ")
    if sp >= int(limit * 0.5):
        cut = cut[:sp]
    return cut.rstrip(" ,;:-") + "…"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def http_get(url: str, *, timeout: int = HTTP_TIMEOUT, attempts: int = HTTP_ATTEMPTS):
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8, application/json;q=0.9, */*;q=0.5",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    }
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r
            last = RuntimeError(f"HTTP {r.status_code}")
        except requests.RequestException as e:  # noqa: PERF203
            last = e
        if i < attempts - 1:
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"요청 실패: {url} ({last})")


# ---------------------------------------------------------------------------
# 날씨 (Open-Meteo)
# ---------------------------------------------------------------------------
def fetch_forecast() -> dict:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LAT}&longitude={LON}"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,"
        "precipitation,weather_code,wind_speed_10m"
        "&hourly=temperature_2m,precipitation_probability,weather_code"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,"
        "precipitation_probability_max,wind_speed_10m_max"
        "&timezone=Asia%2FSeoul&forecast_days=10&wind_speed_unit=kmh"
    )
    return http_get(url).json()


def fetch_air_quality() -> dict:
    url = (
        "https://air-quality-api.open-meteo.com/v1/air-quality"
        f"?latitude={LAT}&longitude={LON}&current=pm10,pm2_5&timezone=Asia%2FSeoul"
    )
    return http_get(url).json()


WMO_KO = {
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림",
    45: "안개", 48: "안개",
    51: "이슬비", 53: "이슬비", 55: "이슬비", 56: "어는 이슬비", 57: "어는 이슬비",
    61: "비", 63: "비", 65: "비", 66: "어는 비", 67: "어는 비",
    71: "눈", 73: "눈", 75: "눈", 77: "눈날림",
    80: "소나기", 81: "소나기", 82: "강한 소나기",
    85: "눈 소나기", 86: "눈 소나기",
    95: "뇌우", 96: "뇌우", 99: "뇌우",
}

# 음성(TTS)용: "오늘 날씨는 ___." 처럼 문장 끝에 붙는 표현
WMO_SPOKEN = {
    0: "맑겠습니다", 1: "대체로 맑겠습니다", 2: "구름이 조금 끼겠습니다", 3: "흐리겠습니다",
    45: "안개가 끼겠습니다", 48: "안개가 끼겠습니다",
    51: "약한 이슬비가 오겠습니다", 53: "이슬비가 오겠습니다", 55: "이슬비가 오겠습니다",
    56: "어는 이슬비가 오겠습니다", 57: "어는 이슬비가 오겠습니다",
    61: "비가 오겠습니다", 63: "비가 오겠습니다", 65: "비가 많이 오겠습니다",
    66: "어는 비가 오겠습니다", 67: "어는 비가 오겠습니다",
    71: "눈이 오겠습니다", 73: "눈이 오겠습니다", 75: "눈이 많이 오겠습니다",
    77: "눈날림이 있겠습니다",
    80: "소나기가 오겠습니다", 81: "소나기가 오겠습니다", 82: "강한 소나기가 오겠습니다",
    85: "눈 소나기가 오겠습니다", 86: "눈 소나기가 오겠습니다",
    95: "천둥번개를 동반한 비가 오겠습니다",
    96: "천둥번개를 동반한 비가 오겠습니다",
    99: "천둥번개를 동반한 비가 오겠습니다",
}


def wmo_label(code) -> str:
    return WMO_KO.get(int(code), "흐림")


def wmo_kind(code) -> str:
    """눈/비/뇌우 구분. 강수 종류가 아니면 빈 문자열."""
    code = int(code)
    if code in (71, 73, 75, 77, 85, 86):
        return "눈"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "비"
    if code in (95, 96, 99):
        return "뇌우"
    return ""


def pm_grade(kind: str, value: float) -> str:
    """환경부 기준 등급(μg/㎥)."""
    if kind == "pm10":
        cuts = [(30, "좋음"), (80, "보통"), (150, "나쁨")]
    else:
        cuts = [(15, "좋음"), (35, "보통"), (75, "나쁨")]
    for limit, label in cuts:
        if value <= limit:
            return label
    return "매우나쁨"


def build_weather(forecast: dict, air: dict | None) -> dict:
    cur = forecast["current"]
    daily = forecast["daily"]
    hourly = forecast["hourly"]

    now = datetime.fromisoformat(cur["time"])
    today = now.date()

    temp = rint(cur["temperature_2m"])
    feels = rint(cur.get("apparent_temperature", cur["temperature_2m"]))
    wind = rint(cur.get("wind_speed_10m") or 0)

    pop_list = daily.get("precipitation_probability_max") or [0] * len(daily["time"])
    wind_list = daily.get("wind_speed_10m_max") or [0] * len(daily["time"])

    days = []
    for i, ds in enumerate(daily["time"]):
        d = date.fromisoformat(ds)
        code = int(daily["weather_code"][i] or 0)
        pop = rint(pop_list[i] or 0)
        wmax = rint(wind_list[i] or 0)
        label = wmo_label(code)
        days.append({
            "date": d,
            "code": code,
            "label": label,
            "cond": label + (" · 강풍" if wmax >= 35 else ""),
            "pop": pop,
            "hi": rint(daily["temperature_2m_max"][i]),
            "lo": rint(daily["temperature_2m_min"][i]),
            "wind_max": wmax,
        })

    # 오늘 09/12/15/18시 시간대별 칩
    h_times = hourly["time"]
    h_temp = hourly["temperature_2m"]
    h_pop = hourly.get("precipitation_probability") or [0] * len(h_times)
    h_code = hourly.get("weather_code") or [0] * len(h_times)
    hours = []
    for h in (9, 12, 15, 18):
        key = f"{today.isoformat()}T{h:02d}:00"
        try:
            idx = h_times.index(key)
        except ValueError:
            continue
        hours.append({
            "label": f"{h:02d}시",
            "temp": rint(h_temp[idx]),
            "pop": rint(h_pop[idx] or 0),
            "code": int(h_code[idx] or 0),
        })

    aq = None
    if air and air.get("current"):
        c = air["current"]
        if c.get("pm10") is not None and c.get("pm2_5") is not None:
            aq = {
                "pm10": rint(c["pm10"]),
                "pm25": rint(c["pm2_5"]),
                "grade10": pm_grade("pm10", c["pm10"]),
                "grade25": pm_grade("pm25", c["pm2_5"]),
                "time": datetime.fromisoformat(c["time"]),
            }

    return {
        "now": now,
        "today": today,
        "temp": temp,
        "feels": feels,
        "wind": wind,
        "hi": days[0]["hi"],
        "lo": days[0]["lo"],
        "pop": days[0]["pop"],
        "cur_code": int(cur.get("weather_code") or 0),
        "cur_label": wmo_label(cur.get("weather_code") or 0),
        "days": days,
        "hours": hours,
        "sunrise": fmt_hm(daily["sunrise"][0]),
        "sunset": fmt_hm(daily["sunset"][0]),
        "air": aq,
    }


def spell_temp(v) -> str:
    v = rint(v)
    return f"영하 {abs(v)}도" if v < 0 else f"{v}도"


def spell_clock(hm: str) -> str:
    """'07:46' -> '오전 7시 46분'."""
    hh, mm = (int(x) for x in hm.split(":"))
    ampm = "오전" if hh < 12 else "오후"
    h12 = hh % 12 or 12
    return f"{ampm} {h12}시 {mm}분" if mm else f"{ampm} {h12}시"


# ---------------------------------------------------------------------------
# 기사 (RSS)
# ---------------------------------------------------------------------------
_TRACKING_PREFIXES = ("at_", "syn-", "utm_")
_TRACKING_KEYS = {"mod", "cid", "fbclid", "gclid", "smid", "partner", "cmpid", "ref", "rss"}


def clean_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    kept = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_KEYS and not k.lower().startswith(_TRACKING_PREFIXES)
    ]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(kept), ""))


def clean_text(text: str) -> str:
    """HTML 태그를 지우고 엔티티를 풀어 한 줄로 정리한다."""
    if not text:
        return ""
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = html.unescape(t)
    t = t.replace("\xa0", " ").replace("\u200b", "")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def parse_pubdate(s: str):
    s = (s or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_feed(content: bytes) -> list[dict]:
    content = content.lstrip(b"\xef\xbb\xbf").strip()
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        text = content.decode("utf-8", errors="replace")
        text = re.sub(r'encoding="[^"]+"', 'encoding="utf-8"', text, count=1)
        root = ET.fromstring(text.encode("utf-8"))

    items: list[dict] = []
    for it in root.findall(".//item"):
        link = (it.findtext("link") or "").strip()
        if not link:
            guid = (it.findtext("guid") or "").strip()
            if guid.startswith("http"):
                link = guid
        items.append({
            "title": clean_text(it.findtext("title") or ""),
            "desc": clean_text(it.findtext("description") or ""),
            "link": clean_url(link),
            "dt": parse_pubdate(it.findtext("pubDate") or ""),
        })

    if not items:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in root.findall("a:entry", ns):
            link_el = e.find("a:link", ns)
            link = link_el.get("href") if link_el is not None else ""
            items.append({
                "title": clean_text(e.findtext("a:title", default="", namespaces=ns) or ""),
                "desc": clean_text(
                    e.findtext("a:summary", default="", namespaces=ns)
                    or e.findtext("a:content", default="", namespaces=ns)
                    or ""
                ),
                "link": clean_url(link or ""),
                "dt": parse_pubdate(
                    e.findtext("a:updated", default="", namespaces=ns)
                    or e.findtext("a:published", default="", namespaces=ns)
                    or ""
                ),
            })
    return items


def fetch_feed(url: str) -> list[dict]:
    return parse_feed(http_get(url).content)


# --- 국내신문 ---------------------------------------------------------------
DOMESTIC_FEEDS = [
    {"url": "https://www.yna.co.kr/rss/economy.xml", "cat": "경제·증시", "source": "연합뉴스", "style": "yonhap"},
    {"url": "https://www.yna.co.kr/rss/politics.xml", "cat": "정치·사법", "source": "연합뉴스", "style": "yonhap"},
    {"url": "https://www.yna.co.kr/rss/society.xml", "cat": "사회", "source": "연합뉴스", "style": "yonhap"},
    {"url": "https://www.yna.co.kr/rss/international.xml", "cat": "국제", "source": "연합뉴스", "style": "yonhap"},
]

# 연합뉴스 피드가 모두/일부 실패했을 때만 추가로 쓰는 예비 피드
DOMESTIC_FALLBACK_FEEDS = [
    {"url": "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02&plink=RSSREADER", "cat": None, "source": "SBS", "style": "plain"},
    {"url": "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01&plink=RSSREADER", "cat": None, "source": "SBS", "style": "plain"},
    {"url": "https://www.khan.co.kr/rss/rssdata/total_news.xml", "cat": None, "source": "경향신문", "style": "plain"},
]

_EXCLUDE_TITLE_RE = re.compile(r"^\s*\[?\s*(부고|인사|동정|표|게시판|포토|화보|사설|칼럼)\s*\]?")
_EXCLUDE_TITLE_CONTAINS = ("이 시각 헤드라인", "오늘의 주요뉴스", "주요뉴스 요약")
_YONHAP_PREFIX_RE = re.compile(r"^\([^)]{1,40}\)\s*(?:[^=]{0,30}(?:기자|특파원|통신원)\s*=\s*)?")

# '정책·세금' 분야로 분류할 만한 뚜렷한 키워드 (경제·정치·사회 피드 기사에만 적용)
POLICY_KEYWORDS = (
    "세금", "세액", "공제", "지원금", "예산", "규제", "법안", "개정", "연금", "건강보험",
    "최저임금", "국세", "관세", "보조금", "재정", "추경", "특별법", "시행령", "법률", "정책", "대책",
)


def is_policy(text: str) -> bool:
    return any(k in text for k in POLICY_KEYWORDS)


def is_excluded_title(title: str, summary: str = "") -> bool:
    if _EXCLUDE_TITLE_RE.match(title):
        return True
    if any(k in title for k in _EXCLUDE_TITLE_CONTAINS):
        return True
    # '■' 불릿으로 시작하는 헤드라인 모음 기사
    if summary.lstrip().startswith("■"):
        return True
    return False


def guess_domestic_cat(text: str) -> str:
    t = text
    if any(k in t for k in ("대통령", "국회", "여당", "야당", "민주당", "국민의힘", "장관", "의원",
                            "탄핵", "헌법재판소", "헌재", "대법원", "검찰", "경찰", "법원", "판결",
                            "구속", "기소", "수사", "소환", "재판")):
        return "정치·사법"
    if is_policy(t):
        return "정책·세금"
    if any(k in t for k in ("증시", "코스피", "코스닥", "주가", "환율", "금리", "반도체", "수출",
                            "무역", "기업", "실적", "투자", "은행", "유가", "부동산", "경제", "산업")):
        return "경제·증시"
    if any(k in t for k in ("북한", "미국", "중국", "일본", "트럼프", "이란", "우크라이나",
                            "가자", "이스라엘", "외교", "유엔", "러시아", "대만", "유럽")):
        return "국제"
    return "사회"


def to_domestic_item(raw: dict, feed: dict, today: date) -> dict | None:
    title = raw["title"]
    if not title or not raw["link"]:
        return None
    desc = raw["desc"]
    if feed.get("style") == "yonhap":
        desc = _YONHAP_PREFIX_RE.sub("", desc)
    if is_excluded_title(title, desc):
        return None
    summary = shorten(desc, 200) or title
    base_cat = feed.get("cat")
    text = title + " " + summary
    if base_cat is None:
        cat = guess_domestic_cat(text)
    elif base_cat in ("경제·증시", "정치·사법", "사회") and is_policy(text):
        cat = "정책·세금"
    else:
        cat = base_cat
    dt = raw["dt"]
    return {
        "title": title,
        "summary": summary,
        "url": raw["link"],
        "dt": dt,
        "source": feed["source"],
        "cat": cat,
        "date": (dt.astimezone(KST).date() if dt else today).isoformat(),
    }


def _dt_key(it: dict):
    return it.get("dt") or datetime.min.replace(tzinfo=timezone.utc)


def collect_domestic(today: date) -> list[dict]:
    """국내 기사 6건을 고른다. 피드 하나가 실패해도 계속 진행한다."""
    feeds_used: list[dict] = []
    items_all: list[dict] = []
    seen_links: set[str] = set()
    seen_titles: set[str] = set()

    def add_items(raw_items: list[dict], feed: dict) -> int:
        added = 0
        for raw in raw_items[:40]:
            it = to_domestic_item(raw, feed, today)
            if not it:
                continue
            lk = it["url"].lower()
            tk = re.sub(r"[\W_]+", "", it["title"]).lower()
            if lk in seen_links or (tk and tk in seen_titles):
                continue
            seen_links.add(lk)
            if tk:
                seen_titles.add(tk)
            items_all.append(it)
            added += 1
        return added

    for feed in DOMESTIC_FEEDS:
        try:
            raw_items = fetch_feed(feed["url"])
        except Exception as e:  # noqa: BLE001
            log(f"[warn] 국내 RSS 실패: {feed['url']} -> {e}")
            continue
        n = add_items(raw_items, feed)
        feeds_used.append(feed)
        log(f"[info] 국내 RSS {feed['url']} -> {len(raw_items)}건 수신, {n}건 사용 가능")

    def pick_six(pool: list[dict]) -> list[dict]:
        by_cat: dict[str, list[dict]] = {}
        for it in sorted(pool, key=_dt_key, reverse=True):
            by_cat.setdefault(it["cat"], []).append(it)

        chosen: list[dict] = []
        chosen_urls: set[str] = set()

        def take(cat: str, n: int) -> None:
            for it in by_cat.get(cat, []):
                if n <= 0 or len(chosen) >= 6:
                    break
                if it["url"] in chosen_urls:
                    continue
                chosen.append(dict(it))
                chosen_urls.add(it["url"])
                n -= 1

        # 분야가 골고루 섞이도록: 정책·세금 1, 경제·증시 1, 정치·사법 2, 사회 1, 국제 1
        take("정책·세금", 1)
        take("경제·증시", 1)
        take("정치·사법", 2)
        take("사회", 1)
        take("국제", 1)
        # 부족하면 최신순으로 채움
        for it in sorted(pool, key=_dt_key, reverse=True):
            if len(chosen) >= 6:
                break
            if it["url"] in chosen_urls:
                continue
            chosen.append(dict(it))
            chosen_urls.add(it["url"])
        return chosen

    chosen = pick_six(items_all)

    # 연합뉴스만으로 6건을 못 채웠거나 특정 피드가 실패했으면 예비 피드도 시도
    need_fallback = len(chosen) < 6 or len(feeds_used) < len(DOMESTIC_FEEDS)
    if need_fallback:
        for feed in DOMESTIC_FALLBACK_FEEDS:
            if len(chosen) >= 6 and len(feeds_used) >= len(DOMESTIC_FEEDS):
                break
            try:
                raw_items = fetch_feed(feed["url"])
            except Exception as e:  # noqa: BLE001
                log(f"[warn] 예비 국내 RSS 실패: {feed['url']} -> {e}")
                continue
            n = add_items(raw_items, feed)
            feeds_used.append(feed)
            log(f"[info] 예비 국내 RSS {feed['url']} -> {len(raw_items)}건 수신, {n}건 추가")
            chosen = pick_six(items_all)

    chosen.sort(key=_dt_key, reverse=True)
    ymd = f"{today:%Y%m%d}"
    articles = []
    for i, it in enumerate(chosen, 1):
        articles.append({
            "id": f"n{ymd}_{i:02d}",
            "section": "domestic",
            "cat": it["cat"],
            "source": it["source"],
            "date": it["date"],
            "title": it["title"],
            "summary": it["summary"],
            "points": [],
            "url": it["url"],
        })
    if len(articles) < 6:
        log(f"[warn] 국내 기사를 {len(articles)}건만 확보했습니다(목표 6건).")
    return articles


# --- 해외신문 ---------------------------------------------------------------
OVERSEAS_OUTLETS = [
    {
        "outlet": "BBC", "source": "BBC News", "prefix": "bbc",
        "feeds": [
            "https://feeds.bbci.co.uk/news/world/rss.xml",
            "https://feeds.bbci.co.uk/news/rss.xml",
        ],
    },
    {
        "outlet": "NYT", "source": "New York Times", "prefix": "nyt",
        "feeds": [
            "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
            "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
        ],
    },
    {
        "outlet": "WSJ", "source": "Wall Street Journal", "prefix": "wsj",
        "feeds": [
            "https://feeds.content.dowjones.io/public/rss/RSSWorldNews",
            "https://feeds.content.dowjones.io/public/rss/WSJcomUSBusiness",
            "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
        ],
    },
    {
        "outlet": "FT", "source": "Financial Times", "prefix": "ft",
        "feeds": [
            "https://www.ft.com/rss/home",
            "https://www.ft.com/rss/world",
        ],
    },
]

STALE_DAYS = 21  # 피드가 멈춰 오래된 기사만 주면 버린다


def collect_overseas(today: date) -> list[dict]:
    now_utc = datetime.now(timezone.utc)
    out: list[dict] = []
    ymd = f"{today:%Y%m%d}"
    for cfg in OVERSEAS_OUTLETS:
        picked: list[dict] = []
        seen: set[str] = set()
        for url in cfg["feeds"]:
            if len(picked) >= 2:
                break
            try:
                raw = fetch_feed(url)
            except Exception as e:  # noqa: BLE001
                log(f"[warn] 해외 RSS 실패: {cfg['outlet']} {url} -> {e}")
                continue
            fresh = []
            stale = 0
            for r in raw[:25]:
                if not r["title"] or not r["link"] or r["link"] in seen:
                    continue
                if r["dt"] is not None and (now_utc - r["dt"]).days > STALE_DAYS:
                    stale += 1
                    continue
                fresh.append(r)
            fresh.sort(key=lambda x: x["dt"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
            for r in fresh:
                if len(picked) >= 2:
                    break
                if r["link"] in seen:
                    continue
                seen.add(r["link"])
                picked.append(r)
            log(
                f"[info] 해외 RSS {cfg['outlet']} {url} -> {len(raw)}건 수신, "
                f"최신 {len(fresh)}건 사용 가능" + (f" (오래된 기사 {stale}건 제외)" if stale else "")
            )
        for j, r in enumerate(picked[:2], 1):
            dt = r["dt"]
            out.append({
                "id": f"ov{ymd}_{cfg['prefix']}{j}",
                "section": "overseas",
                "outlet": cfg["outlet"],
                "cat": cfg["outlet"],
                "source": cfg["source"],
                "date": (dt.astimezone(KST).date() if dt else today).isoformat(),
                "title": r["title"],
                "summary": shorten(r["desc"], 200) or r["title"],
                "points": [],
                "url": r["link"],
            })
        if len(picked) < 2:
            log(f"[warn] {cfg['outlet']} 기사를 {len(picked)}건만 확보했습니다(목표 2건).")
    if len(out) < 8:
        log(f"[warn] 해외 기사를 {len(out)}건만 확보했습니다(목표 8건).")
    return out


# ---------------------------------------------------------------------------
# 음성 안내 문구 (TTS)
# ---------------------------------------------------------------------------
def build_weather_tts(w: dict) -> str:
    now = w["now"]
    days = w["days"]
    ampm = "오전" if now.hour < 12 else "오후"
    h12 = now.hour % 12 or 12

    parts = [f"{fmt_md_week_long(now.date())} 날씨입니다."]
    parts.append(
        f"{ampm} {h12}시 현재 서울 {LOC_NAME} 기온은 {spell_temp(w['temp'])}, "
        f"체감 온도는 {spell_temp(w['feels'])}입니다."
    )
    parts.append(f"오늘 날씨는 {WMO_SPOKEN.get(int(days[0]['code']), '흐리겠습니다')}.")
    parts.append(f"오늘 최저 기온은 {spell_temp(w['lo'])}, 최고 기온은 {spell_temp(w['hi'])}입니다.")
    if w["wind"] >= 20:
        parts.append(f"바람은 시속 {w['wind']}킬로미터로 강하게 붑니다.")
    elif w["wind"] >= 5:
        parts.append(f"바람은 시속 {w['wind']}킬로미터로 붑니다.")
    else:
        parts.append("바람은 약하게 붑니다.")
    if w["pop"] >= 20:
        kind = wmo_kind(days[0]["code"]) or "비"
        parts.append(f"{kind} 예보가 있어 강수 확률은 {w['pop']}퍼센트입니다.")
    else:
        parts.append(f"강수 확률은 {w['pop']}퍼센트입니다.")
    if w["air"]:
        parts.append(f"미세먼지는 {w['air']['grade10']}, 초미세먼지는 {w['air']['grade25']} 수준입니다.")

    if len(days) > 1:
        d1 = days[1]
        parts.append(f"내일 {WEEKDAYS[d1['date'].weekday()]}요일은 {WMO_SPOKEN.get(d1['code'], '흐리겠습니다')}.")
        if d1["pop"] >= 20:
            kind1 = wmo_kind(d1["code"]) or "비"
            parts.append(f"내일 {kind1} 예보가 있어 강수 확률은 {d1['pop']}퍼센트입니다.")
        parts.append(f"내일 최저 기온은 {spell_temp(d1['lo'])}, 최고 기온은 {spell_temp(d1['hi'])}입니다.")
    if len(days) > 2:
        d2 = days[2]
        parts.append(f"모레 {WEEKDAYS[d2['date'].weekday()]}요일은 {WMO_SPOKEN.get(d2['code'], '흐리겠습니다')}.")
        if d2["pop"] >= 20:
            kind2 = wmo_kind(d2["code"]) or "비"
            parts.append(f"모레 {kind2} 예보가 있어 강수 확률은 {d2['pop']}퍼센트입니다.")
    later = [d for d in days[3:] if d["pop"] >= 20]
    if later:
        names = ", ".join(
            f"{d['date'].month}월 {d['date'].day}일 {WEEKDAYS[d['date'].weekday()]}요일" for d in later[:4]
        )
        kinds = {wmo_kind(d["code"]) or "비" for d in later}
        kind = "눈" if "눈" in kinds else ("비" if "비" in kinds else "강수")
        parts.append(f"이어서 {names}에 {kind} 소식이 있습니다.")
    parts.append(f"오늘 해돋이는 {spell_clock(w['sunrise'])}, 일몰은 {spell_clock(w['sunset'])}입니다.")
    parts.append("오늘도 좋은 하루 되세요.")
    return " ".join(parts)


def speech_clean(text: str) -> str:
    """TTS로 읽기 좋게 기호를 정리한다."""
    t = text or ""
    t = t.replace("’", "'").replace("‘", "'")
    t = t.replace("…", ", ").replace("·", " ").replace("→", "에서 ").replace("~", "에서 ")
    t = t.replace("—", ", ").replace("–", ", ")
    t = re.sub(r"\.{2,}", ", ", t)
    for ch in "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳■▲":
        t = t.replace(ch, " ")
    t = re.sub(r"[\[\]\(\)\{\}<>\"“”「」『』]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^[\s,:.]+", "", t)
    t = re.sub(r"[\s,]+$", "", t)
    return t


def first_sentence(text: str, max_len: int = 70) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    m = re.search(r"^(.*?[.!?])(?:\s|$)", t)
    s = m.group(1) if m else t
    if len(s) > max_len:
        s = s[:max_len].rstrip() + "…"
    return s


OUTLET_SPOKEN = {"BBC": "BBC", "NYT": "뉴욕타임스", "WSJ": "월스트리트저널", "FT": "파이낸셜타임스"}


def build_news_tts(dom: list[dict], ov: list[dict], today: date) -> str:
    parts = [f"{fmt_md_week_long(today)} 아침, 주요 뉴스입니다."]
    if dom:
        parts.append("먼저 국내 소식입니다.")
        for a in dom:
            title = speech_clean(a["title"])
            sent = speech_clean(first_sentence(a["summary"], 70))
            if sent and sent != title:
                parts.append(f"{title}. {sent}")
            else:
                parts.append(f"{title}.")
    if ov:
        parts.append("해외 소식입니다.")
        for outlet in ("BBC", "NYT", "WSJ", "FT"):
            items = [a for a in ov if a["outlet"] == outlet]
            if not items:
                continue
            parts.append(f"{OUTLET_SPOKEN[outlet]} 소식입니다.")
            for a in items:
                parts.append(f"{speech_clean(a['title'])}.")
    parts.append("이상 오늘의 아침 뉴스였습니다.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# TTS (edge-tts)
# ---------------------------------------------------------------------------
async def _edge_save(text: str, voice: str, out_path: str) -> None:
    import edge_tts  # 지연 import (--dry-run 에서는 설치 없이도 동작)

    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)


def generate_tts(text: str, out_path: Path, voice: str = TTS_VOICE, attempts: int = 3) -> None:
    """edge-tts로 MP3를 만든다. 일시적 오류는 몇 초 쉬었다가 다시 시도한다."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            if out_path.exists():
                out_path.unlink()
            asyncio.run(_edge_save(text, voice, str(out_path)))
            if out_path.exists() and out_path.stat().st_size > 2000:
                return
            last = RuntimeError("생성된 파일이 비어 있음")
        except Exception as e:  # noqa: BLE001
            last = e
        log(f"[warn] TTS 시도 {i + 1}/{attempts} 실패 ({out_path.name}): {last}")
        if i < attempts - 1:
            time.sleep(2 + 3 * i)
    raise UpdateError(f"TTS 생성 실패 ({out_path.name}): {last}")


# ---------------------------------------------------------------------------
# MP3 길이 계산 (표준 라이브러리만 사용)
# ---------------------------------------------------------------------------
_BR_MPEG1_L3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
_BR_MPEG2_L3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
_SR = {
    3: [44100, 48000, 32000],   # MPEG1
    2: [22050, 24000, 16000],   # MPEG2
    0: [11025, 12000, 8000],    # MPEG2.5
}


def mp3_duration(path: Path) -> float:
    """CBR MP3의 길이(초)를 대략 계산한다. (ffprobe 없이 동작)"""
    data = Path(path).read_bytes()
    i = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        i = 10 + size
    n = len(data)
    while i + 4 <= n:
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            b1, b2 = data[i + 1], data[i + 2]
            version = (b1 >> 3) & 0x03   # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
            layer = (b1 >> 1) & 0x03     # 1=Layer III, 2=Layer II, 3=Layer I
            br_idx = (b2 >> 4) & 0x0F
            sr_idx = (b2 >> 2) & 0x03
            if version in _SR and layer == 1 and br_idx not in (0, 15) and sr_idx != 3:
                table = _BR_MPEG1_L3 if version == 3 else _BR_MPEG2_L3
                bitrate = table[br_idx] * 1000
                if bitrate:
                    return round((n - i) * 8 / bitrate, 2)
            i += 1
        else:
            i += 1
    return 0.0


# ---------------------------------------------------------------------------
# index.html 갱신
# ---------------------------------------------------------------------------
def put_between(text: str, start_marker: str, end_marker: str, inner: str) -> str:
    cs, ce = text.count(start_marker), text.count(end_marker)
    if cs != 1 or ce != 1:
        raise UpdateError(f"index.html 마커 개수가 올바르지 않습니다: {start_marker!r} (start {cs}, end {ce})")
    a = text.index(start_marker) + len(start_marker)
    b = text.index(end_marker)
    if b < a:
        raise UpdateError(f"index.html 마커 순서가 잘못되었습니다: {start_marker!r}")
    return text[:a] + inner + text[b:]


def _html_mark(name: str):
    return f"<!-- AUTO:{name}_START -->", f"<!-- AUTO:{name}_END -->"


def _js_article_line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def render_index(html_text: str, w: dict, dom: list[dict], ov: list[dict], today: date,
                 w_dur: float, n_dur: float) -> str:
    days = w["days"]

    # ---- 홈 상단 헤더 ----
    header = (
        f"{today.year}년 {today.month}월 {today.day}일 {WEEKDAYS[today.weekday()]}요일 · "
        f"아침 업데이트 · 국내 {len(dom)}건 · 해외 {len(ov)}건"
    )

    # ---- 날씨 히어로 ----
    whsub = f"{DISTRICT} · {w['now']:%H:%M} 기준"
    sun = f"일출 {w['sunrise']}<br>일몰 {w['sunset']}"
    temp_text = f"{w['temp']}°"

    cond = f"{w['cur_label']} · 체감 {w['feels']}°"
    if w["pop"] >= 20:
        kind = wmo_kind(days[0]["code"]) or "강수"
        cond += f" · {kind} {w['pop']}%"

    if w["air"]:
        a = w["air"]
        air_line = (
            f"미세먼지 {a['grade10']}(PM10 {a['pm10']}) · 초미세 {a['grade25']}(PM2.5 {a['pm25']})"
            f" · {a['time'].hour:02d}시 기준"
        )
    else:
        air_line = "대기질 정보 없음"
    meta = (
        f"최저 {w['lo']}° / 최고 {w['hi']}° · 강수 {w['pop']}% · 바람 {w['wind']} km/h<br>\n"
        f"          {air_line}"
    )

    # ---- 시간대별 칩 5개 (09/12/15/18시 + 내일) ----
    chips: list[str] = []
    for h in w["hours"]:
        kind = wmo_kind(h["code"])
        p_text = f"{kind} {h['pop']}%" if (kind and h["pop"] >= 20 and kind != "뇌우") else f"{h['pop']}%"
        chips.append(
            f'<div class="hour-chip"><div class="t">{h["label"]}</div>'
            f'<div class="v">{h["temp"]}°</div><div class="p">{p_text}</div></div>'
        )
    if len(days) > 1:
        d1 = days[1]
        kind1 = wmo_kind(d1["code"])
        p_text = f"{kind1} {d1['pop']}%" if (kind1 and d1["pop"] >= 20) else f"{d1['pop']}%"
        chips.append(
            f'<div class="hour-chip"><div class="t">내일</div>'
            f'<div class="v">{d1["lo"]}/{d1["hi"]}°</div><div class="p">{p_text}</div></div>'
        )
    hours_inner = "\n          " + "\n          ".join(chips) + "\n          "

    # ---- 10일 예보 요약 문구 ----
    s1 = (
        f"오늘({fmt_md_week(days[0]['date'])})은 체감 {w['feels']}°C, "
        f"최저 {w['lo']}°C·최고 {w['hi']}°C이고 바람은 {w['wind']} km/h입니다."
    )
    if w["pop"] >= 20:
        s1 += f" 강수 확률은 {w['pop']}%입니다."
    summary_parts = [s1]
    if len(days) > 1:
        d1 = days[1]
        s2 = f"내일({fmt_md_week(d1['date'])})은 {d1['cond']}이고 {d1['lo']}/{d1['hi']}°C"
        if d1["pop"] >= 20:
            s2 += f"(강수 {d1['pop']}%)"
        summary_parts.append(s2 + "입니다.")
    if len(days) > 2:
        d2 = days[2]
        s3 = f"모레({fmt_md_week(d2['date'])})는 {d2['cond']}"
        if d2["pop"] >= 20:
            s3 += f"({d2['pop']}%)"
        summary_parts.append(s3 + " 예상입니다.")
    later = [
        f"{d['date'].month}/{d['date'].day}({WEEKDAYS[d['date'].weekday()]}) {d['pop']}%"
        for d in days[3:] if d["pop"] >= 20
    ]
    if later:
        summary_parts.append(f"{', '.join(later)}에도 눈·비 소식이 있습니다.")
    elif not any(d["pop"] >= 20 for d in days):
        summary_parts.append("이번 10일 예보에는 눈·비 소식이 없습니다.")
    line1 = " ".join(summary_parts)

    if w["air"]:
        aq_line = (
            f"대기질(PM10·PM2.5)은 Open-Meteo 대기질 API, "
            f"{w['air']['time']:%Y-%m-%d %H:00} 기준입니다."
        )
    else:
        aq_line = "대기질 정보는 이번 갱신에서 가져오지 못했습니다."
    attr_line = '<a href="https://open-meteo.com/">Open-Meteo</a> · 날씨·대기질 데이터 (CC BY 4.0)'
    fcattr_inner = f"\n        {line1}<br>\n        {aq_line}<br>\n        {attr_line}\n      "

    fmeta = f"{days[0]['date']:%Y.%m.%d} ~ {days[-1]['date']:%Y.%m.%d}"

    # ---- HTML 마커 치환 ----
    replacements = [
        ("HEADER", header),
        ("WHSUB", whsub),
        ("SUN", sun),
        ("TEMP", temp_text),
        ("COND", cond),
        ("META", meta),
        ("WTIME", f"0:00 / {fmt_mmss(w_dur)}"),
        ("NTIME", f"0:00 / {fmt_mmss(n_dur)}"),
        ("HOURS", hours_inner),
        ("JUMP_DOM", f"국내신문 {len(dom)}건"),
        ("JUMP_OV", f"해외신문 {len(ov)}건"),
        ("FCMETA", fmeta),
        ("FCATTR", fcattr_inner),
    ]
    text = html_text
    for name, inner in replacements:
        start, end = _html_mark(name)
        text = put_between(text, start, end, inner)

    # ---- ARTICLES 배열 ----
    total_articles = len(dom) + len(ov)
    art_lines = ["const ARTICLES = ["]
    k = 0
    if dom:
        art_lines.append(f"  // === 국내신문 ({len(dom)}건) ===")
        for a in dom:
            k += 1
            art_lines.append("  " + _js_article_line(a) + ("," if k < total_articles else ""))
    if dom and ov:
        art_lines.append("")
    if ov:
        art_lines.append(f"  // === 해외신문 (BBC · NYT · WSJ · FT, 각 2건 = 총 {len(ov)}건) ===")
        for a in ov:
            k += 1
            art_lines.append("  " + _js_article_line(a) + ("," if k < total_articles else ""))
    art_lines.append("];")
    articles_inner = "\n".join(art_lines) + "\n"
    text = put_between(text, "// AUTO:ARTICLES_START\n", "// AUTO:ARTICLES_END", articles_inner)

    # ---- FORECAST 배열 ----
    fc_lines = ["const FORECAST = ["]
    for i, d in enumerate(days):
        fc_obj = {
            "day": f"{d['date']:%m/%d} {WEEKDAYS[d['date'].weekday()]}",
            "cond": d["cond"],
            "pop": f"{d['pop']}%",
            "hi": d["hi"],
            "lo": d["lo"],
        }
        fc_lines.append("  " + json.dumps(fc_obj, ensure_ascii=False) + ("," if i < len(days) - 1 else ""))
    fc_lines.append("];")
    forecast_inner = "\n".join(fc_lines) + "\n"
    text = put_between(text, "// AUTO:FORECAST_START\n", "// AUTO:FORECAST_END", forecast_inner)

    # ---- 음성 길이(fallbackSec) ----
    text = put_between(
        text, "// AUTO:FALLBACK_W_START\n  ", "\n  // AUTO:FALLBACK_W_END",
        f"fallbackSec: {w_dur:.2f}",
    )
    text = put_between(
        text, "// AUTO:FALLBACK_N_START\n  ", "\n  // AUTO:FALLBACK_N_END",
        f"fallbackSec: {n_dur:.2f}",
    )
    return text


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="GTK 아침뉴스 자동 갱신")
    ap.add_argument("--dry-run", action="store_true", help="조회만 하고 파일은 쓰지 않음")
    ap.add_argument("--skip-tts", action="store_true", help="음성 MP3는 새로 만들지 않음")
    args = ap.parse_args(argv)

    now_kst = datetime.now(KST)
    today = now_kst.date()
    log(f"[start] GTK 아침뉴스 갱신 시작 ({now_kst:%Y-%m-%d %H:%M:%S} KST)")

    # 1) 날씨 + 대기질
    try:
        forecast = fetch_forecast()
    except Exception as e:  # noqa: BLE001
        raise UpdateError(f"날씨 API 호출 실패: {e}") from e
    try:
        air = fetch_air_quality()
    except Exception as e:  # noqa: BLE001
        log(f"[warn] 대기질 API 실패(대기질 없이 계속): {e}")
        air = None
    w = build_weather(forecast, air)
    log(
        f"[info] 날씨: {w['temp']}°(체감 {w['feels']}°) {w['cur_label']} / "
        f"최저 {w['lo']}° 최고 {w['hi']}° / 강수 {w['pop']}% / 바람 {w['wind']} km/h"
    )
    if w["air"]:
        log(
            f"[info] 대기질: PM10 {w['air']['pm10']}μg/㎥({w['air']['grade10']}), "
            f"PM2.5 {w['air']['pm25']}μg/㎥({w['air']['grade25']}), {w['air']['time']:%H:00} 기준"
        )
    else:
        log("[info] 대기질: 없음")

    # 2) 기사
    dom = collect_domestic(today)
    ov = collect_overseas(today)
    if not dom and not ov:
        raise UpdateError("국내·해외 기사를 하나도 가져오지 못했습니다.")
    log(f"[info] 기사: 국내 {len(dom)}건, 해외 {len(ov)}건")
    for a in dom:
        log(f"   [국내/{a['cat']}] {a['source']} · {a['date']} | {a['title'][:70]} | {a['url']}")
    for a in ov:
        log(f"   [해외/{a['outlet']}] {a['source']} · {a['date']} | {a['title'][:70]} | {a['url']}")

    # 3) 음성 원고
    weather_tts = build_weather_tts(w)
    news_tts = build_news_tts(dom, ov, today)
    log(f"[info] 음성 원고 길이: 날씨 {len(weather_tts)}자, 뉴스 {len(news_tts)}자")

    if args.dry_run:
        log("[dry-run] 날씨 음성 원고: " + weather_tts)
        log("[dry-run] 뉴스 음성 원고: " + news_tts)
        log("[dry-run] 파일은 쓰지 않았습니다.")
        return 0

    # 4) 음성 생성 (임시 파일 -> 둘 다 성공하면 교체)
    w_tmp = WEATHER_MP3.with_name("weather-briefing.new.mp3")
    n_tmp = NEWS_MP3.with_name("news-briefing.new.mp3")
    try:
        if args.skip_tts:
            log("[info] --skip-tts: 기존 MP3를 그대로 둡니다.")
            w_dur = mp3_duration(WEATHER_MP3)
            n_dur = mp3_duration(NEWS_MP3)
        else:
            log("[info] 날씨 음성 생성 중...")
            generate_tts(weather_tts, w_tmp)
            log("[info] 뉴스 음성 생성 중...")
            generate_tts(news_tts, n_tmp)
            w_dur = mp3_duration(w_tmp)
            n_dur = mp3_duration(n_tmp)
        log(f"[info] 음성 길이: 날씨 {w_dur:.1f}초, 뉴스 {n_dur:.1f}초")

        # 5) index.html 갱신 (메모리에서 먼저 완성)
        html_text = INDEX_HTML.read_text(encoding="utf-8")
        updated = render_index(html_text, w, dom, ov, today, w_dur, n_dur)

        # 6) 파일 반영
        if not args.skip_tts:
            os.replace(w_tmp, WEATHER_MP3)
            os.replace(n_tmp, NEWS_MP3)
        INDEX_HTML.write_text(updated, encoding="utf-8")
    except Exception:
        for tmp in (w_tmp, n_tmp):
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        raise

    log(f"[done] index.html 갱신 완료 ({len(updated.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UpdateError as e:
        print(f"[error] {e}", file=sys.stderr, flush=True)
        sys.exit(1)
