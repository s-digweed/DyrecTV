#!/usr/bin/env python3
"""sat.tv EPG -> SATTV_EN.xml.gz + SATTV_AR.xml.gz (needs `requests`).

Replaces iptv-org's sat.tv grabber, which sends one request per channel per day (~4,400 a run)
although every sat.tv request already returns the whole schedule of one satellite package; that
got the run rate-limited (HTTP 429). Here each package page is fetched once per day per language,
with a pause between requests, and every channel is read from it.

Channel ids are English: a slug of the English name + ".EN" (MBC1.EN). Arabic channels are paired
with their English twin by the channel logo, which sat.tv shares between its English and Arabic
pages, and get the same name + ".AR" (MBC1.AR); unpaired ones get a romanized slug + ".AR".
sattv_ar_matches.txt lists every pairing. Times on the site are Europe/London; output is UTC.
If a run gets nothing (blocked), the previous files are kept.
"""
import datetime as dt
import gzip
import html
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

import requests

URL = "https://www.sat.tv/wp-content/themes/twentytwenty-child/ajax_chaines.php"
SITE = "https://sat.tv"
DAYS = 2                      # sat.tv publishes about 2 days ahead
PAUSE = 6                     # seconds between requests
RETRIES = 3                   # per request, on 429 / 5xx / network errors
GIVE_UP = 3                   # failed pages in a row -> stop that language (blocked, not slow)
LONDON = ZoneInfo("Europe/London")
CHANNEL_LISTS = "https://raw.githubusercontent.com/iptv-org/epg/master/sites/sat.tv/sat.tv_{lang}.channels.xml"

# (satellite, lineup) packages, from iptv-org's sat.tv config
LINEUPS = [(2, 55), (2, 58), (2, 53), (2, 57), (2, 54), (2, 56), (1, 48), (1, 44), (1, 42), (1, 39), (1, 37),
           (1, 38), (1, 68), (1, 47), (1, 41), (1, 49), (1, 46), (1, 35), (1, 43), (1, 45), (1, 50), (1, 71),
           (1, 40), (1, 72), (1, 33), (8, 62), (8, 63), (8, 64), (8, 65), (8, 66), (8, 67)]

HEADERS = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
           "Accept": "application/json, text/plain, */*", "User-Agent": "axios/1.7.7"}

AR2LAT = {"ا": "a", "أ": "a", "إ": "i", "آ": "a", "ء": "", "ؤ": "u", "ئ": "i", "ب": "b", "ت": "t", "ث": "th",
          "ج": "j", "ح": "h", "خ": "kh", "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh", "ص": "s",
          "ض": "d", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh", "ف": "f", "ق": "q", "ك": "k", "ل": "l", "م": "m",
          "ن": "n", "ه": "h", "ة": "a", "و": "w", "ي": "y", "ى": "a", "پ": "p", "چ": "ch", "ڤ": "v", "گ": "g"}


def slug(name):
    words = []
    for w in html.unescape(name).replace("&", " and ").replace("+", " plus ").split():
        w = "".join(AR2LAT.get(ch, ch) for ch in w)
        words.append(w[:1].upper() + w[1:])               # keep "HD", "MBC"; "mwfy" -> "Mwfy"
    return re.sub(r"[^A-Za-z0-9]+", "", "".join(words)) or "Channel"


def pick_lineups():
    """Fewest packages that still cover every channel in iptv-org's lists (greedy set cover)."""
    members = {lu: set() for lu in LINEUPS}
    try:
        for lang in ("en", "ar"):
            text = requests.get(CHANNEL_LISTS.format(lang=lang), timeout=60).text
            for sat, lu, name in re.findall(r'site_id="(\d+)#(\d+)#([^"]*)"', text):
                key = (int(sat), int(lu))
                if key in members:
                    members[key].add((lang, name))
    except Exception as e:                                   # no list -> fetch every package
        print(f"  channel lists unavailable ({e}); fetching all {len(LINEUPS)} packages")
        return LINEUPS
    left, chosen = set().union(*members.values()), []
    while left:
        best = max(LINEUPS, key=lambda lu: len(members[lu] & left))
        if not members[best] & left:
            break
        chosen.append(best)
        left -= members[best]
    return chosen or LINEUPS


def fetch(session, lang, sat, lineup, day):
    data = {"dateFiltre": day.isoformat(), "hoursFiltre": "0", "satLineup": str(lineup), "satSatellite": str(sat),
            "userDateTime": str(int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)),
            "userTimezone": "Europe/London"}
    for attempt in range(RETRIES):
        try:
            r = session.post(URL, data=data, headers={**HEADERS, "Cookie": f"pll_language={lang}"}, timeout=90)
            if r.status_code == 200 and "channel-title" in r.text:
                return r.text
            print(f"  {lang} {sat}#{lineup} {day}: HTTP {r.status_code}"
                  + (" (Cloudflare page)" if "Cloudflare" in r.text[:2000] else ""))
            if r.status_code not in (429, 500, 502, 503, 504):
                return None
        except requests.RequestException as e:
            print(f"  {lang} {sat}#{lineup} {day}: {e}")
        if attempt + 1 < RETRIES:
            time.sleep(20 * (attempt + 1))                   # back off: 20 s, 40 s
    return None


def text_of(block, cls):
    m = re.search(rf"<span class='{cls}'[^>]*>(.*?)</span>", block, re.S)
    return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def parse(page, day):
    """-> {name: {"logo": url, "progs": [(start_utc, stop_utc, title, desc, category, image)]}}"""
    out = {}
    body = page[page.find("main-container-channels-events"):]
    for block in re.split(r"<div class='container-channel-events ?'>", body)[1:]:
        name = text_of(block, "channel-title")
        if not name:
            continue
        logo = re.search(r"class='channel-logo' src='([^']*)'", block)
        ch = out.setdefault(name, {"logo": SITE + logo.group(1) if logo and logo.group(1).startswith("/")
                                   else (logo.group(1) if logo else ""), "progs": []})
        for ev in re.split(r"<div class='container-event ", block)[1:]:
            m = re.search(r"(\d{2})/(\d{2})\s+(\d{2}):(\d{2})", text_of(ev, "event-data-date"))
            info = text_of(ev, "event-data-info")
            d = re.search(r"(\d{1,2})h(\d{2})", info)
            title = text_of(ev, "event-data-title")
            if not (m and d and title):
                continue
            dd, mm, hh, mi = map(int, m.groups())
            year = day.year + (1 if mm < day.month - 6 else -1 if mm > day.month + 6 else 0)   # Dec <-> Jan
            start = dt.datetime(year, mm, dd, hh, mi, tzinfo=LONDON).astimezone(dt.timezone.utc)
            stop = start + dt.timedelta(hours=int(d.group(1)), minutes=int(d.group(2)))
            img = re.search(r"<div class='event-logo'><img (?![^>]*no-img)[^>]*src='([^']*)'", ev)
            image = (SITE + img.group(1) if img.group(1).startswith("/") else img.group(1)) if img else ""
            cat = info.split(" - Duration")[0].strip() if " - Duration" in info else ""
            ch["progs"].append((start, stop, title, text_of(ev, "event-data-desc"), cat, image))
    return out


def grab(lang, lineups):
    session, chans, got, failed = requests.Session(), {}, 0, 0
    today = dt.datetime.now(dt.timezone.utc).date()
    pages = [(sat, lu, today + dt.timedelta(days=n)) for sat, lu in lineups for n in range(DAYS)]
    for sat, lu, day in pages:
        if failed >= GIVE_UP:
            print(f"sat.tv {lang}: {GIVE_UP} pages failed in a row - looks blocked, stopping {lang}")
            break
        page = fetch(session, lang, sat, lu, day)
        time.sleep(PAUSE)
        if not page:
            failed += 1
            continue
        failed = 0
        got += 1
        for name, ch in parse(page, day).items():
            c = chans.setdefault(name, {"logo": ch["logo"], "progs": {}})
            c["logo"] = c["logo"] or ch["logo"]
            for p in ch["progs"]:
                c["progs"].setdefault(p[0], p)                # one programme per start time
    print(f"sat.tv {lang}: {got}/{len(pages)} pages, {len(chans)} channels, "
          f"{sum(len(c['progs']) for c in chans.values())} programmes")
    return chans


def esc(s):
    return html.escape(s or "", quote=True)


def write(path, chans, ids, lang):
    ts = lambda t: t.strftime("%Y%m%d%H%M%S +0000")
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="s-digweed sattv_epg.py">']
    order = sorted(chans, key=lambda n: ids[n].lower())
    for name in order:
        icon = f'<icon src="{esc(chans[name]["logo"])}"/>' if chans[name]["logo"] else ""
        lines.append(f'<channel id="{esc(ids[name])}"><display-name lang="{lang}">{esc(name)}</display-name>{icon}</channel>')
    for name in order:
        progs = sorted(chans[name]["progs"].values())
        for i, (start, stop, title, desc, cat, image) in enumerate(progs):
            if i + 1 < len(progs) and stop > progs[i + 1][0]:
                stop = progs[i + 1][0]                       # no overlaps
            if stop <= start:
                continue
            x = f'<programme start="{ts(start)}" stop="{ts(stop)}" channel="{esc(ids[name])}">'
            x += f'<title lang="{lang}">{esc(title)}</title>'
            if desc:
                x += f'<desc lang="{lang}">{esc(desc)}</desc>'
            if cat:
                x += f'<category lang="{lang}">{esc(cat)}</category>'
            if image:
                x += f'<icon src="{esc(image)}"/>'
            lines.append(x + "</programme>")
    lines.append("</tv>")
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def unique_ids(names, make):
    ids, used = {}, set()
    for name in sorted(names):
        base = make(name)
        cid, n = base, 2
        while cid in used:
            cid = f"{base[:-3]}{n}{base[-3:]}"
            n += 1
        used.add(cid)
        ids[name] = cid
    return ids


def main():
    lineups = pick_lineups()
    print(f"packages: {len(lineups)} of {len(LINEUPS)} -> {lineups}")
    en = grab("en", lineups)
    ar = grab("ar", lineups)

    en_ids = unique_ids(en, lambda n: slug(n) + ".EN")
    by_logo = {}
    for name, c in en.items():
        if c["logo"]:
            by_logo.setdefault(c["logo"], name)
    twin = {name: by_logo.get(c["logo"]) for name, c in ar.items()}
    ar_ids = unique_ids(ar, lambda n: (en_ids[twin[n]][:-3] if twin.get(n) else slug(n)) + ".AR")

    if any(c["progs"] for c in en.values()):
        write("SATTV_EN.xml.gz", en, en_ids, "en")
    else:
        print("no English programmes - keeping the previous SATTV_EN.xml.gz")
    if any(c["progs"] for c in ar.values()):
        write("SATTV_AR.xml.gz", ar, ar_ids, "ar")
        paired = sorted((n for n in ar if twin.get(n)), key=lambda n: ar_ids[n].lower())
        alone = sorted((n for n in ar if not twin.get(n)), key=lambda n: ar_ids[n].lower())
        with open("sattv_ar_matches.txt", "w", encoding="utf-8") as f:
            f.write(f"sat.tv Arabic channels: {len(paired)} paired with their English twin by logo, "
                    f"{len(alone)} romanized\n\nPAIRED (id, Arabic name <- English name)\n")
            f.writelines(f"{ar_ids[n]}\t{n}\t<- {twin[n]}\n" for n in paired)
            f.write("\nROMANIZED (no English twin)\n")
            f.writelines(f"{ar_ids[n]}\t{n}\n" for n in alone)
    else:
        print("no Arabic programmes - keeping the previous SATTV_AR.xml.gz")
    if not any(c["progs"] for c in en.values()) and not any(c["progs"] for c in ar.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
