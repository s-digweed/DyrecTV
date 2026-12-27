#!/usr/bin/env python3
"""sat.tv EPG -> SATTV_EN.xml.gz + SATTV_AR.xml.gz. Run from a home connection (Termux: sattv.sh).

A plain form request to sat.tv's schedule endpoint, the way iptv-org's sat.tv grabber does it:
standard library only, honestly identified as a script, once per package per day per language with a
pause between requests. Cloudflare refuses datacenter IPs (GitHub runners, VPNs) outright; if this
connection is refused too, the run stops and the previous files are kept. No attempt is made to get
around Cloudflare.

Channel ids are English: a slug of the English name + ".EN" (MBC1.EN). Arabic channels are paired
with their English twin by the channel logo, which sat.tv shares between its English and Arabic
pages, and get the same name + ".AR" (MBC1.AR); unpaired ones get a romanized slug + ".AR".
Times on the site are Europe/London; output is UTC.
"""
import datetime as dt
import gzip
import html
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

URL = "https://www.sat.tv/wp-content/themes/twentytwenty-child/ajax_chaines.php"
GUIDE_PAGE = {"en": "https://www.sat.tv/tv-channels/", "ar": "https://www.sat.tv/ar/tv-channels/"}
SITE = "https://sat.tv"
DAYS = 2                      # sat.tv publishes about 2 days ahead
PAUSE = 6                     # seconds between requests
RETRIES = 3                   # per request, on 429 / 5xx / network errors
GIVE_UP = 3                   # failed pages in a row -> stop that language (blocked, not slow)


class _UKTime(dt.tzinfo):
    """Europe/London without a tz database (Termux's Python has none): GMT, and BST (+1)
    from 01:00 UTC on the last Sunday of March to 01:00 UTC on the last Sunday of October."""

    @staticmethod
    def _last_sunday(year, month):
        d = dt.date(year, month, 31)
        return d - dt.timedelta(days=(d.weekday() + 1) % 7)

    def _is_bst(self, local):
        start = dt.datetime.combine(self._last_sunday(local.year, 3), dt.time(1))   # 01:00 GMT
        end = dt.datetime.combine(self._last_sunday(local.year, 10), dt.time(1))    # 01:00 GMT (02:00 BST)
        naive = local.replace(tzinfo=None)
        return start + dt.timedelta(hours=1) <= naive < end + dt.timedelta(hours=1)

    def utcoffset(self, d):
        return dt.timedelta(hours=1) if self._is_bst(d) else dt.timedelta(0)

    def dst(self, d):
        return dt.timedelta(hours=1) if self._is_bst(d) else dt.timedelta(0)

    def tzname(self, d):
        return "BST" if self._is_bst(d) else "GMT"


try:
    LONDON = ZoneInfo("Europe/London")
except Exception:                                            # no tz database (Termux): built-in UK rules
    LONDON = _UKTime()
UA = "sattv_epg/1.1 (personal TV guide; +https://github.com/s-digweed/DyrecTV)"
CHANNEL_LISTS = "https://raw.githubusercontent.com/iptv-org/epg/master/sites/sat.tv/sat.tv_{lang}.channels.xml"

# (satellite, lineup) packages, from iptv-org's sat.tv config
LINEUPS = [(2, 55), (2, 58), (2, 53), (2, 57), (2, 54), (2, 56), (1, 48), (1, 44), (1, 42), (1, 39), (1, 37),
           (1, 38), (1, 68), (1, 47), (1, 41), (1, 49), (1, 46), (1, 35), (1, 43), (1, 45), (1, 50), (1, 71),
           (1, 40), (1, 72), (1, 33), (8, 62), (8, 63), (8, 64), (8, 65), (8, 66), (8, 67)]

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
            with urllib.request.urlopen(CHANNEL_LISTS.format(lang=lang), timeout=60) as r:
                text = r.read().decode("utf-8")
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


class Direct:
    """Plain HTTP (stdlib): POST the schedule form, as iptv-org's sat.tv grabber does."""

    def __init__(self):
        self.refused = set()

    def fetch(self, lang, sat, lineup, day):
        if lang in self.refused:
            return None
        data = {"dateFiltre": day.isoformat(), "hoursFiltre": "0", "satLineup": str(lineup), "satSatellite": str(sat),
                "userDateTime": str(int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)),
                "userTimezone": "Europe/London"}
        body = urllib.parse.urlencode(data).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                   "Cookie": f"pll_language={lang}",                  # the site's own language switch
                   "User-Agent": UA, "Accept": "text/html, */*",
                   "Referer": GUIDE_PAGE[lang]}
        for attempt in range(RETRIES):
            status, text = 0, ""
            try:
                req = urllib.request.Request(URL, data=body, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=60) as r:
                    status, text = r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                status = e.code
                try:
                    text = e.read().decode("utf-8", "replace")
                except Exception:
                    text = ""
            except Exception as e:
                print(f"  {lang} {sat}#{lineup} {day}: {str(e)[:160]}")
            if status == 200 and "channel-title" in text:
                return text
            if status:
                cf = "Cloudflare" in text[:3000] or "Attention Required" in text[:3000]
                print(f"  {lang} {sat}#{lineup} {day}: HTTP {status}" + (" (Cloudflare page)" if cf else ""))
                if status == 403 and cf:
                    print(f"  sat.tv refused this connection ({lang}). From a home connection this usually works;"
                          " from a datacenter or VPN IP it won't. Stopping - previous files kept.")
                    self.refused.add(lang)
                    return None
                if status not in (429, 500, 502, 503, 504):
                    return None
            if attempt + 1 < RETRIES:
                time.sleep(20 * (attempt + 1))               # back off: 20 s, 40 s
        return None

    def close(self):
        pass


def text_of(block, cls):
    m = re.search(rf"<span class='{cls}'[^>]*>(.*?)</span>", block, re.S)
    return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def parse(page, day):
    """-> {name: {"logo": url, "progs": [(start_utc, stop_utc, title, desc, category, image)]}}"""
    out = {}
    body = page[page.find("main-container-channels-events"):]
    # every channel block: plain, "channel-hidden" (shown by the site's Load more button) and "no-events";
    # not the "-arrows" buttons inside each block
    for block in re.split(r"<div class='container-channel-events(?:\s+[^'\-][^']*|\s*)'>", body)[1:]:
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


def grab(fetcher, lang, lineups):
    chans, got, failed = {}, 0, 0
    today = dt.datetime.now(dt.timezone.utc).date()
    pages = [(sat, lu, today + dt.timedelta(days=n)) for sat, lu in lineups for n in range(DAYS)]
    for sat, lu, day in pages:
        if failed >= GIVE_UP:
            print(f"sat.tv {lang}: {GIVE_UP} pages failed in a row - looks blocked, stopping {lang}")
            break
        page = fetcher.fetch(lang, sat, lu, day)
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
    listed = len(chans)
    chans = {n: c for n, c in chans.items() if c["progs"]}     # sat.tv lists many channels with no schedule
    print(f"sat.tv {lang}: {got}/{len(pages)} pages, {len(chans)} channels with programmes ({listed} listed), "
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
    fetcher = Direct()
    en = grab(fetcher, "en", lineups)
    ar = grab(fetcher, "ar", lineups)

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
    else:
        print("no Arabic programmes - keeping the previous SATTV_AR.xml.gz")
    if not any(c["progs"] for c in en.values()) and not any(c["progs"] for c in ar.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
