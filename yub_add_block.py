#!/usr/bin/env python3
"""Add one Yub Network schedule upload to Yub.xml (DyrecTV repo).

Usage:  python3 yub_add_block.py Yub.xml Yub_Network_11-28-2026.xml

- Keeps every real programme already in Yub.xml.
- Adds the upload's real programmes (everything except "Channel Off Air"),
  converted to UTC on channel "YubNetwork", with all their source fields
  (sub-title, desc, episode-num, rating, category, icon, new) kept as-is.
- A programme from the upload replaces anything already in Yub.xml at that time.
- House format on the upload's programmes: an on-screen "S01 E02" goes next to each
  xmltv_ns number, and in a two-segment slot (sub-title "A / B") a description split
  by a blank line is joined with " / " on one line.
- Rebuilds the OFFLINE filler on the usual 12-hour grid (00:00 / 12:00 UTC),
  same title and description as before, over the file's existing span.
- Fixes the source's broken "-0230" offset: Yub airs on US Eastern time,
  so -0230 is read as EST (-0500) in winter and EDT (-0400) in summer.
- Writes Yub.xml in place. Refuses to write if anything looks wrong.
"""
import sys, re, copy
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

CH = "YubNetwork"
OFF_SRC = "channel off air"


def eastern_offset(local):
    """US Eastern offset for a local wall-clock time: EDT 2nd Sun Mar - 1st Sun Nov."""
    y = local.year
    mar = datetime(y, 3, 8); dst_start = mar + timedelta(days=(6 - mar.weekday()) % 7, hours=2)
    nov = datetime(y, 11, 1); dst_end = nov + timedelta(days=(6 - nov.weekday()) % 7, hours=2)
    return timedelta(hours=-4) if dst_start <= local < dst_end else timedelta(hours=-5)


def to_utc(ts):
    m = re.fullmatch(r"(\d{14})\s*([+-]\d{4})?", (ts or "").strip())
    if not m:
        raise ValueError(f"bad timestamp {ts!r}")
    local = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    off = m.group(2) or "+0000"
    if off in ("-0230", "-0330"):            # broken source offset -> real US Eastern
        delta = eastern_offset(local)
    else:
        sign = 1 if off[0] == "+" else -1
        delta = sign * timedelta(hours=int(off[1:3]), minutes=int(off[3:5]))
    return local - delta


def fmt(dt):
    return dt.strftime("%Y%m%d%H%M%S") + " +0000"


def main(cur_path, src_path):
    cur = ET.parse(cur_path).getroot()
    src = ET.parse(src_path).getroot()

    fill = [p for p in cur.findall("programme") if "OFFLINE" in (p.findtext("title") or "").upper()]
    if not fill:
        sys.exit("ABORT: no OFFLINE filler found in Yub.xml - is this the right file? Nothing written.")
    f_title, f_desc = fill[0].findtext("title"), fill[0].findtext("desc")
    allp = cur.findall("programme")
    span_a = min(to_utc(p.get("start")) for p in allp)
    span_b = max(to_utc(p.get("stop")) for p in allp)

    # existing real programmes, keyed by UTC start
    real = {}
    for p in allp:
        if p in fill:
            continue
        real[to_utc(p.get("start"))] = (to_utc(p.get("stop")), p)

    # the upload's real programmes
    new = []
    for p in src.findall("programme"):
        if (p.findtext("title") or "").strip().lower() == OFF_SRC:
            continue
        a, b = to_utc(p.get("start")), to_utc(p.get("stop"))
        q = copy.deepcopy(p)
        q.set("start", fmt(a)); q.set("stop", fmt(b)); q.set("channel", CH)
        st = q.find("sub-title")                 # house style: "Rebirth (2)" -> "Rebirth: Part 2"
        if st is not None and st.text:
            st.text = re.sub(r"\s*\((\d{1,2})\)$", r": Part \1", st.text.strip())
        ens = q.findall("episode-num")           # house style: on-screen "S01 E02" beside xmltv_ns "0.1."
        ns = next((e for e in ens if e.get("system") == "xmltv_ns"), None)
        if ns is not None and not any(e.get("system") == "onscreen" for e in ens):
            m = re.fullmatch(r"\s*(\d+)\s*\.\s*(\d+)\s*\.\s*", ns.text or "")
            if m:
                on = ET.Element("episode-num", {"system": "onscreen"})
                on.text = f"S{int(m.group(1)) + 1:02d} E{int(m.group(2)) + 1:02d}"
                q.insert(list(q).index(ns), on)
        d = q.find("desc")                       # house style: two-segment slots join descs with " / "
        if (st is not None and " / " in (st.text or "")
                and d is not None and d.text and re.search(r"\n\s*\n", d.text)):
            d.text = re.sub(r"\s*\n\s*\n\s*", " / ", d.text.strip())
        new.append((a, b, q))
    if not new:
        sys.exit("ABORT: the upload has no real programmes. Nothing written.")
    new.sort(key=lambda r: r[0])
    na, nb = new[0][0], new[-1][1]
    for k in [k for k, (e, _) in real.items() if k < nb and e > na]:   # upload replaces overlaps
        del real[k]
    for a, b, q in new:
        real[a] = (b, q)
    span_a, span_b = min(span_a, na), max(span_b, nb)

    rows = sorted((a, b, p) for a, (b, p) in real.items())
    for (a1, b1, p1), (a2, b2, p2) in zip(rows, rows[1:]):
        if b1 > a2:
            sys.exit(f"ABORT: overlap {fmt(a1)} {p1.findtext('title')} / {fmt(a2)} "
                     f"{p2.findtext('title')}. Nothing written.")

    tv = ET.Element("tv", {"generator-info-name": "Yub-epg"})
    ch = ET.SubElement(tv, "channel", {"id": CH})
    ET.SubElement(ch, "display-name").text = "Yub Network"

    def filler(a, b):
        t = a
        while t < b:
            g = t.replace(hour=0, minute=0, second=0)
            nxt = next(g + timedelta(hours=h) for h in (12, 24, 36) if g + timedelta(hours=h) > t)
            e = min(nxt, b)
            fp = ET.SubElement(tv, "programme", {"start": fmt(t), "stop": fmt(e), "channel": CH})
            ET.SubElement(fp, "title", {"lang": "en"}).text = f_title
            ET.SubElement(fp, "desc", {"lang": "en"}).text = f_desc
            t = e

    cursor = span_a
    for a, b, p in rows:
        if a > cursor:
            filler(cursor, a)
        p.set("channel", CH)
        tv.append(p)
        cursor = max(cursor, b)
    if cursor < span_b:
        filler(cursor, span_b)

    ET.indent(tv, space="  ")
    out = ET.tostring(tv, encoding="unicode")
    if "\ufffd" in out:
        sys.exit("ABORT: garbled characters (U+FFFD) in the result. Nothing written.")
    with open(cur_path, "w", encoding="utf-8") as f:
        f.write("<?xml version='1.0' encoding='utf-8'?>\n" + out + "\n")
    print(f"Added {len(new)} programmes {fmt(na)} -> {fmt(nb)} | real total {len(rows)} | "
          f"guide {fmt(span_a)} -> {fmt(span_b)}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
