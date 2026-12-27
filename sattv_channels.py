#!/usr/bin/env python3
"""Build a clean sat.tv channels file for the iptv-org grabber (stdlib only).

iptv-org's sat.tv lists repeat every channel once per satellite lineup (~15k rows for ~1,100
channels), and most rows have no xmltv_id, so the grabber would fall back to the raw site_id
("1#33#Abu Dhabi HD") as the channel id and output each channel many times. This keeps the
first row per channel name and gives every channel a stable id: a slug of the English name
plus ".EN". Arabic channels get a romanized slug plus ".AR" here;
sattv_ar_ids.py later swaps in the English twin's name (same schedule) after the grab.

usage: python3 sattv_channels.py <lang> <iptv-org channels.xml> <output channels.xml>
"""
import html
import re
import sys

ROW = re.compile(r'<channel site="sat\.tv" site_id="([^"]*)" lang="(\w+)" xmltv_id="([^"]*)">([^<]*)</channel>')


AR2LAT = {"ا": "a", "أ": "a", "إ": "i", "آ": "a", "ء": "", "ؤ": "u", "ئ": "i", "ب": "b", "ت": "t", "ث": "th",
          "ج": "j", "ح": "h", "خ": "kh", "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh", "ص": "s",
          "ض": "d", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh", "ف": "f", "ق": "q", "ك": "k", "ل": "l", "م": "m",
          "ن": "n", "ه": "h", "ة": "a", "و": "w", "ي": "y", "ى": "a", "پ": "p", "چ": "ch", "ڤ": "v", "گ": "g"}


def romanize(name):
    """Arabic letters -> Latin, word by word, each word capitalised (fallback ids only)."""
    words = html.unescape(name).split()
    out = []
    for w in words:
        w = "".join(AR2LAT.get(ch, ch) for ch in w)
        out.append(w[:1].upper() + w[1:])                    # "HD" stays "HD", "mwfy" -> "Mwfy"
    return " ".join(out)


def slug(name):
    s = html.unescape(name)
    s = s.replace("&", " and ").replace("+", " plus ")
    s = re.sub(r"[^A-Za-z0-9]+", "", romanize(s))       # English letters and digits only
    return s or "Channel"


def main():
    lang, src, out = sys.argv[1], sys.argv[2], sys.argv[3]
    suffix = "." + lang.upper()                              # AbuDhabiHD.EN / AbuDhabiHD.AR
    rows = ROW.findall(open(src, encoding="utf-8").read())
    seen_names, used_ids, lines = set(), set(), []
    for site_id, row_lang, xmltv_id, name in rows:
        key = html.unescape(name).strip().casefold()
        if not key or key in seen_names:
            continue
        seen_names.add(key)
        cid = slug(name) + suffix
        base, n = cid, 2
        while cid in used_ids:                               # "MBC 1" vs "MBC1" etc.
            cid = f"{base[:-len(suffix)]}{n}{suffix}"
            n += 1
        used_ids.add(cid)
        lines.append(f'  <channel site="sat.tv" site_id="{site_id}" lang="{row_lang}" '
                     f'xmltv_id="{html.escape(cid, quote=True)}">{name}</channel>')
    with open(out, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<channels>\n' + "\n".join(lines) + "\n</channels>\n")
    print(f"sat.tv {lang}: {len(rows)} rows -> {len(lines)} channels -> {out}")


if __name__ == "__main__":
    main()
