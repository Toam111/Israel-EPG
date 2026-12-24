#!/usr/bin/env python3
"""Build a plain XMLTV guide using HOT's public programme schedule."""
import argparse
import gzip
import json
import os
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

API_URL = "https://www.hot.net.il/HotCmsApiFront/api/ProgramsSchedual/GetProgramsSchedual"
ISRAEL = ZoneInfo("Asia/Jerusalem")
DATE_FORMAT = "%Y/%m/%d %H:%M:%S"

# HOT's internal channel ID: (XMLTV id, display name).
# Add only confirmed channel matches. The XMLTV id must match the M3U tvg-id.
CHANNEL_MAP = {
    "606": ("cinema-family-HOT", "HOT Cinema Family"),
    "575": ("together-YES", "תרבות ישראלית"),
    "458": ("ftv-il-YES", "ערוץ האופנה הישראלי"),
    "457": ("design-channel-YES", "ערוץ העיצוב"),
    "237": ("fox-business-HOT", "Fox Business"),
    "116": ("euronews-HOT", "Euronews"),
}


def download_schedule():
    today = datetime.now(ISRAEL).date()
    payload = {
        "ProgramsStartDateTime": today.strftime("%Y/%m/%d") + " 00:00:00",
        "ProgramsEndDateTime": (today + timedelta(days=5)).strftime("%Y/%m/%d") + " 23:59:59",
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": "Israel-EPG/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        raw = response.read()
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)

    result = json.loads(raw.decode("utf-8-sig"))
    if isinstance(result, str):
        result = json.loads(result)
    return result


def parse_time(value):
    return datetime.strptime(value, DATE_FORMAT).replace(tzinfo=ISRAEL)


def xmltv_time(value):
    return value.strftime("%Y%m%d%H%M%S %z")


def clean(value):
    # Remove characters that are prohibited in XML 1.0.
    return "".join(c for c in str(value or "") if (
        c in "\t\n\r" or 0x20 <= ord(c) <= 0xD7FF
        or 0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF
    )).strip()


def build_guide(response, require_fresh=False):
    if response.get("isError") is not False:
        raise ValueError("HOT returned an error or unexpected response.")
    records = response["data"]["programsDetails"]
    if not isinstance(records, list) or not records:
        raise ValueError("HOT returned no programme details.")

    schedules = {cid: [] for cid in CHANNEL_MAP}
    seen = set()
    for record in records:
        cid = str(record.get("channelID", ""))
        if cid not in schedules:
            continue
        start = parse_time(record["programStartTime"])
        stop = parse_time(record["programEndTime"])
        title = clean(record.get("programTitle"))
        desc = clean(record.get("synopsis"))
        if not title or stop.astimezone(timezone.utc) <= start.astimezone(timezone.utc):
            continue
        key = (cid, start, stop, title)
        if key in seen:
            continue
        seen.add(key)
        schedules[cid].append((start, stop, title, desc))

    guide = ET.Element("tv", {"generator-info-name": "Israel-EPG HOT"})
    now = datetime.now(ISRAEL)
    for cid, (xml_id, name) in CHANNEL_MAP.items():
        programmes = schedules[cid]
        if not programmes:
            raise ValueError(f"No programmes found for HOT channel {cid}.")
        if require_fresh and not any(stop > now + timedelta(hours=12) for _, stop, _, _ in programmes):
            raise ValueError(f"HOT channel {cid} has no sufficiently fresh schedule.")
        channel = ET.SubElement(guide, "channel", {"id": xml_id})
        ET.SubElement(channel, "display-name", {"lang": "en"}).text = name

    for cid, (xml_id, _) in CHANNEL_MAP.items():
        for start, stop, title, desc in sorted(schedules[cid], key=lambda p: p[0]):
            p = ET.SubElement(guide, "programme", {
                "channel": xml_id,
                "start": xmltv_time(start),
                "stop": xmltv_time(stop),
            })
            ET.SubElement(p, "title", {"lang": "he"}).text = title
            if desc:
                ET.SubElement(p, "desc", {"lang": "he"}).text = desc

    ET.indent(guide, space="  ")
    return guide, sum(len(p) for p in schedules.values()), len(records)


def write_xml_atomic(guide, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as f:
        temp = Path(f.name)
        ET.ElementTree(guide).write(f, encoding="utf-8", xml_declaration=True)
    try:
        ET.parse(temp)
        os.replace(temp, destination)
    finally:
        if temp.exists():
            temp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Use a saved public JSON response (offline test).")
    parser.add_argument("--output", type=Path, default=Path("hot_epg.xml"))
    args = parser.parse_args()

    try:
        if args.input:
            with args.input.open(encoding="utf-8-sig") as f:
                response = json.load(f)
        else:
            response = download_schedule()
        guide, count, total = build_guide(response, require_fresh=args.input is None)
        write_xml_atomic(guide, args.output)
        print(f"Wrote {args.output}: {len(CHANNEL_MAP)} channel(s), {count} programmes from {total} source records.")
    except Exception as exc:
        print(f"EPG update failed; previous XML not replaced: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
