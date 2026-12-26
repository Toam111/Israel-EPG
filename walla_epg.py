#!/usr/bin/env python3
"""Generate XMLTV from the public Walla HOT television schedule.

The selected channels were matched against the supplied HOT EPG and M3U.
Only the four verified mappings below are exported. No existing HOT XML
is modified. Run on GitHub Actions, or test against the saved HTML/ZIP.
"""
import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ISRAEL = ZoneInfo("Asia/Jerusalem")
CHANNEL_MAP = {
    207: ("history-YES", "ערוץ ההיסטוריה"),
    3723: ("fox-business-HOT", "Fox Business"),
    3513: ("euronews-HOT", "Euronews"),
    3831: ("design-channel-YES", "ערוץ העיצוב"),
}
GUIDE_URL = "https://tv-guide.walla.co.il/"
BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

def decode_lz_base64(encoded):
    """Decode a base64-alphabet LZ string embedded in the public HTML."""
    alphabet = {c: i for i, c in enumerate(BASE64_ALPHABET)}
    stream = iter(alphabet[c] for c in encoded.rstrip("="))
    value = next(stream)
    left = 6

    def read_bits(n):
        nonlocal value, left
        result = 0
        for i in range(n):
            if not left:
                value = next(stream)
                left = 6
            left -= 1
            result |= ((value >> left) & 1) << i
        return result

    tag = read_bits(2)
    if tag == 2:
        return ""
    if tag not in (0, 1):
        raise ValueError("Invalid compressed data")
    word = chr(read_bits(8 if tag == 0 else 16))
    dictionary = {3: word}
    size, width, remaining = 4, 3, 4
    output = [word]
    while True:
        code = read_bits(width)
        if code in (0, 1):
            dictionary[size] = chr(read_bits(8 if code == 0 else 16))
            code = size
            size += 1
            remaining -= 1
        elif code == 2:
            return "".join(output).encode(
                "utf-16-le", "surrogatepass"
            ).decode("utf-16-le")
        if remaining == 0:
            remaining = 1 << width
            width += 1
        if code in dictionary:
            entry = dictionary[code]
        elif code == size:
            entry = word + word[0]
        else:
            raise ValueError("Invalid compressed dictionary reference")
        output.append(entry)
        dictionary[size] = word + entry[0]
        size += 1
        remaining -= 1
        word = entry
        if remaining == 0:
            remaining = 1 << width
            width += 1

def extract_channels(html, expected_day=None):
    m = re.search(
        r'window\.loadDataState\s*=\s*"([A-Za-z0-9+/=]+)"', html
    )
    if not m:
        raise ValueError("Walla schedule data not found in HTML")
    try:
        data = json.loads(urllib.parse.unquote(decode_lz_base64(m.group(1))))
    except (StopIteration, KeyError) as e:
        raise ValueError("Incomplete or invalid compressed data") from e
    keys = [
        k for k in data
        if k.startswith("TvGuideIndex_hot_")
        and (expected_day is None or k.startswith(f"TvGuideIndex_hot_{expected_day}_"))
    ]
    if len(keys) != 1:
        raise ValueError(f"Expected one HOT schedule for {expected_day or 'snapshot'}")
    actual_day = date.fromisoformat(keys[0].split("_")[2])
    node = data[keys[0]]["data"]["channels"]
    channels = node["data"]
    if node.get("result") != "success" or not isinstance(channels, list) or not channels:
        raise ValueError(f"No channel data for {actual_day}")
    return actual_day, channels

def fetch_day(day):
    url = GUIDE_URL + "?" + urllib.parse.urlencode({
        "provider": "hot", "ts": day.isoformat()
    })
    # Same anonymous, public GET as the successful diagnostic.
    with urllib.request.urlopen(url, timeout=45) as response:
        return response.read().decode("utf-8")

def from_snapshot(path):
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".html")]
            if len(names) != 1:
                raise ValueError("Expected exactly one HTML file in ZIP")
            return archive.read(names[0]).decode("utf-8")
    return path.read_text(encoding="utf-8")

def parse_time(value):
    # Walla's public programme times are local Israeli wall-clock times.
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ISRAEL)

def xmltv_time(value):
    return value.strftime("%Y%m%d%H%M%S %z")

def clean(value):
    if not isinstance(value, str):
        return ""
    # XML 1.0 cannot contain certain control characters.
    return "".join(
        c for c in value
        if c in "\t\n\r" or 0x20 <= ord(c) <= 0xD7FF
        or 0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF
    ).strip()

def extract_programmes(day, channels):
    by_code = {int(c["channel_code"]): c for c in channels}
    results = []
    for code, (channel_id, _) in CHANNEL_MAP.items():
        channel = by_code.get(code)
        if channel is None:
            raise ValueError(f"Missing Walla channel {code} on {day}")
        count = 0
        for item in channel.get("schedule", []):
            start = parse_time(item["start_time"])
            stop = parse_time(item["end_time"])
            title = clean(item.get("title_name"))
            if not title or stop <= start:
                continue
            if (start.date() != day and stop.date() != day):
                continue
            results.append((channel_id, start, stop, title, clean(item.get("synopsis"))))
            count += 1
        if not count:
            raise ValueError(f"No valid programmes for {channel_id} on {day}")
        print(f"{day} {channel_id}: {count} programmes")
    return results

def write_xml(programmes, output):
    root = ET.Element("tv", {"generator-info-name": "Walla EPG XMLTV"})
    for channel_id, name in CHANNEL_MAP.values():
        channel = ET.SubElement(root, "channel", {"id": channel_id})
        ET.SubElement(channel, "display-name", {"lang": "he"}).text = name
    unique = {}
    for item in programmes:
        unique[(item[0], item[1])] = item
    rows = sorted(unique.values(), key=lambda p: (p[0], p[1]))
    if not rows:
        raise ValueError("No programmes to write")
    for channel_id, start, stop, title, desc in rows:
        programme = ET.SubElement(root, "programme", {
            "start": xmltv_time(start), "stop": xmltv_time(stop), "channel": channel_id,
        })
        ET.SubElement(programme, "title", {"lang": "he"}).text = title
        if desc:
            ET.SubElement(programme, "desc", {"lang": "he"}).text = desc
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tmp = output.with_name(output.name + ".tmp")
    tree.write(tmp, encoding="utf-8", xml_declaration=True)
    ET.parse(tmp)
    tmp.replace(output)
    print(f"Wrote {len(CHANNEL_MAP)} channels and {len(rows)} programmes to {output}")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Saved Walla HTML or ZIP; no network")
    parser.add_argument("--days", type=int, default=3, choices=range(1, 6),
                        help="Days from today to fetch, inclusive of today (default: 3)")
    parser.add_argument("--output", type=Path, default=Path("walla_epg.xml"))
    args = parser.parse_args()
    try:
        programmes = []
        if args.snapshot:
            day, channels = extract_channels(from_snapshot(args.snapshot))
            programmes.extend(extract_programmes(day, channels))
        else:
            today = datetime.now(ISRAEL).date()
            for offset in range(args.days):
                day = today + timedelta(days=offset)
                _, channels = extract_channels(fetch_day(day), day)
                programmes.extend(extract_programmes(day, channels))
                if offset < args.days - 1:
                    time.sleep(1)
        write_xml(programmes, args.output)
        return 0
    except Exception as e:
        print(f"Walla EPG update failed; previous XML not replaced: {e}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    sys.exit(main())
