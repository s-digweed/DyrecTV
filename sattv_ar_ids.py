#!/usr/bin/env python3
"""Give sat.tv Arabic channels the English twin's tvg-id (stdlib only).

sat.tv names channels in Arabic on its Arabic pages, and iptv-org's EN/AR lists can't be lined up
by name or position. The schedules can: the same channel airs at the same start/stop times with the
same programme images in both languages. Each Arabic channel whose schedule clearly matches one
English channel gets that channel's id with ".AR" (MBC1.EN -> MBC1.AR); the rest keep their
romanized ".AR" id from sattv_channels.py. Writes a report of every match and miss.

usage: python3 sattv_ar_ids.py SATTV_EN.xml SATTV_AR.xml [report.txt]
"""
import collections
import re
import sys
import xml.etree.ElementTree as ET

MIN_SHARED = 3        # programmes in common
MIN_SCORE = 0.6       # shared / smaller schedule
MARGIN = 1.5          # best must beat the runner-up by this factor


def signatures(root):
    sig = collections.defaultdict(set)
    for p in root.iter("programme"):
        icon = p.find("icon")
        img = icon.get("src", "") if icon is not None else (p.findtext("image") or "").strip()   # grabber may emit <image>
        sig[p.get("channel")].add((p.get("start"), p.get("stop"), img))
    return sig


def main():
    en_path, ar_path = sys.argv[1], sys.argv[2]
    report_path = sys.argv[3] if len(sys.argv) > 3 else "sattv_ar_matches.txt"
    en_root, ar_tree = ET.parse(en_path).getroot(), ET.parse(ar_path)
    ar_root = ar_tree.getroot()
    en_sig, ar_sig = signatures(en_root), signatures(ar_root)

    index = collections.defaultdict(set)                     # signature -> English channels
    for ch, sigs in en_sig.items():
        for s in sigs:
            index[s].add(ch)

    scored = []                                              # (score, ar, en)
    for ar_ch, sigs in ar_sig.items():
        counts = collections.Counter()
        for s in sigs:
            w = 1.0 if s[2] else 0.25                        # image-bearing slots count most
            for en_ch in index.get(s, ()):
                counts[en_ch] += w
        ranked = []
        for en_ch, c in counts.items():
            shared = len(sigs & en_sig[en_ch])
            score = shared / max(1, min(len(sigs), len(en_sig[en_ch])))
            ranked.append((c, score, shared, en_ch))
        ranked.sort(reverse=True)
        if not ranked:
            continue
        c, score, shared, en_ch = ranked[0]
        runner = ranked[1][0] if len(ranked) > 1 else 0
        if shared >= MIN_SHARED and score >= MIN_SCORE and c >= MARGIN * runner:
            scored.append((score, c, ar_ch, en_ch))

    scored.sort(reverse=True)                                # one Arabic channel per English channel
    taken_en, mapping = set(), {}
    for score, c, ar_ch, en_ch in scored:
        if en_ch in taken_en or ar_ch in mapping:
            continue
        taken_en.add(en_ch)
        mapping[ar_ch] = (en_ch, score)

    existing = {c.get("id") for c in ar_root.findall("channel")}
    used, new_id = set(), {}
    for ar_ch in sorted(existing):
        if ar_ch in mapping:
            cand = re.sub(r"\.EN$", "", mapping[ar_ch][0]) + ".AR"
        else:
            cand = ar_ch
        base, n = cand, 2
        while cand in used:
            cand = f"{base[:-3]}{n}.AR"
            n += 1
        used.add(cand)
        new_id[ar_ch] = cand

    names = {c.get("id"): (c.findtext("display-name") or "") for c in ar_root.findall("channel")}
    en_names = {c.get("id"): (c.findtext("display-name") or "") for c in en_root.findall("channel")}
    for c in ar_root.findall("channel"):
        c.set("id", new_id.get(c.get("id"), c.get("id")))
    for p in ar_root.iter("programme"):
        p.set("channel", new_id.get(p.get("channel"), p.get("channel")))
    ar_tree.write(ar_path, encoding="UTF-8", xml_declaration=True)

    matched = [k for k in existing if k in mapping]
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(f"sat.tv Arabic -> English ids: {len(matched)} matched, {len(existing) - len(matched)} kept romanized "
                f"({len(ar_sig)} Arabic channels had programmes)\n\nMATCHED (Arabic name -> English twin, score)\n")
        for k in sorted(matched, key=lambda k: new_id[k]):
            f.write(f"{new_id[k]}\t{names.get(k, '')}\t<- {en_names.get(mapping[k][0], '')}\t{mapping[k][1]:.2f}\n")
        f.write("\nNOT MATCHED (romanized id kept)\n")
        for k in sorted(set(existing) - set(matched), key=lambda k: new_id[k]):
            f.write(f"{new_id[k]}\t{names.get(k, '')}\t{'no programmes' if k not in ar_sig else 'no clear English twin'}\n")
    print(f"sat.tv AR ids: {len(matched)}/{len(existing)} matched to English twins -> {report_path}")


if __name__ == "__main__":
    main()
