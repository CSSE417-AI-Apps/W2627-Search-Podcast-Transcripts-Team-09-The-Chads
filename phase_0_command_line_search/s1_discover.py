"""Stage 1: discover episodes.

Step 1, fetch_feeds(): download each podcast's RSS feed listed in
data/podcasts.json and save the server's exact bytes as
data/{folder_name}/feed.xml.

Step 2, parse_feeds(): read only the saved feed.xml files (no network)
and write data/{folder_name}/show.json and episodes.json. To re-parse
without downloading, comment out fetch_feeds() at the bottom.

Run from the repo root:
    py phase_0_command_line_search/s1_discover.py
    py phase_0_command_line_search/s1_discover.py --podcast practical-ai
"""

import argparse
import hashlib
import html
import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

PODCASTS_FILE = "data/podcasts.json"
DATA_DIR = "data"

# Some podcast hosts reject Python's default User-Agent ("Python-urllib/3.x"),
# so we send a plain, generic one instead.
USER_AGENT = "podcast-transcript-search/0.1"
TIMEOUT_SECONDS = 60

# XML namespaces used by podcast feeds. ElementTree writes a namespaced tag
# as "{url}name", so these let us say ITUNES + "duration" instead.
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
PODCAST = "{https://podcastindex.org/namespace/1.0}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


def fetch_feeds(only_podcast=None):
    """Download every feed in podcasts.json and save it as feed.xml.

    Always re-downloads (feeds are small and change when new episodes come
    out). One failing feed prints an error and the others still run.
    """
    podcasts = load_podcasts()
    if only_podcast:
        podcasts = [p for p in podcasts if p["folder_name"] == only_podcast]
        if not podcasts:
            print(f"No podcast with folder_name '{only_podcast}' in {PODCASTS_FILE}")
            return

    for podcast in podcasts:
        folder = os.path.join(DATA_DIR, podcast["folder_name"])
        feed_path = os.path.join(folder, "feed.xml")
        print(f"Fetching {podcast['title']} ...")
        try:
            size = download(podcast["feed_url"], feed_path)
            print(f"  saved {feed_path} ({size:,} bytes)")
        except Exception as error:
            print(f"  FAILED: {error}")


def parse_feeds(only_podcast=None):
    """Turn each saved feed.xml into show.json and episodes.json.

    Reads only files on disk, so it can be rerun without the network.
    Always rewrites both outputs; filenames come out the same every time
    because they are hashes of each episode's guid.
    """
    podcasts = load_podcasts()
    if only_podcast:
        podcasts = [p for p in podcasts if p["folder_name"] == only_podcast]

    for podcast in podcasts:
        folder = os.path.join(DATA_DIR, podcast["folder_name"])
        feed_path = os.path.join(folder, "feed.xml")
        if not os.path.exists(feed_path):
            print(f"Skipping {podcast['title']}: no {feed_path} (run fetch_feeds first)")
            continue

        channel = ET.parse(feed_path).getroot().find("channel")
        show = parse_show(channel)
        episodes = parse_episodes(channel, podcast["title"])

        write_json(os.path.join(folder, "show.json"), show)
        write_json(os.path.join(folder, "episodes.json"), episodes)
        with_vtt = sum(1 for e in episodes if e["vtt_url"])
        print(f"{podcast['title']}: {len(episodes)} episodes, {with_vtt} with VTT")


def parse_show(channel):
    """Pull the show-level fields out of the feed's <channel>."""
    image = channel.find(ITUNES + "image")
    if image is not None:
        image_url = image.get("href")
    else:
        image_url = channel.findtext("image/url")
    return {
        "title": text_of(channel, "title"),
        "image": image_url,
        "link": text_of(channel, "link"),
        "author": text_of(channel, ITUNES + "author"),
        "description": strip_html(text_of(channel, "description")
                                  or text_of(channel, ITUNES + "summary")),
    }


def parse_episodes(channel, show_title):
    """Return every <item> as an episode dict, oldest first.

    Skips (with a warning) episodes whose guid is missing or repeated,
    since their filename would not be unique.
    """
    episodes = []
    seen_guids = set()
    for item in channel.findall("item"):
        title = text_of(item, "title")
        guid = text_of(item, "guid")
        if not guid:
            print(f"  WARNING ({show_title}): no guid, skipping '{title}'")
            continue
        if guid in seen_guids:
            print(f"  WARNING ({show_title}): duplicate guid, skipping '{title}'")
            continue
        seen_guids.add(guid)

        enclosure = item.find("enclosure")
        episodes.append({
            "guid": guid,
            "filename": guid_to_filename(guid),
            "title": title,
            "date": iso_date(text_of(item, "pubDate")),
            "description": strip_html(text_of(item, "description")
                                      or text_of(item, ITUNES + "summary")
                                      or text_of(item, CONTENT + "encoded")),
            "audio_url": enclosure.get("url") if enclosure is not None else None,
            "audio_type": enclosure.get("type") if enclosure is not None else None,
            "duration_seconds": duration_to_seconds(text_of(item, ITUNES + "duration")),
            "vtt_url": find_vtt_url(item),
        })

    # Feeds list newest first; we want oldest first. ISO dates sort as text.
    episodes.sort(key=lambda e: e["date"] or "")
    return episodes


def guid_to_filename(guid):
    """16-character hex name for an episode, the same on every run.

    Uses hashlib, not Python's hash(), which changes each time Python starts.
    """
    return hashlib.blake2b(guid.encode("utf-8"), digest_size=8).hexdigest()


def find_vtt_url(item):
    """URL of the episode's <podcast:transcript type="text/vtt">, or None."""
    for transcript in item.findall(PODCAST + "transcript"):
        if transcript.get("type") == "text/vtt":
            return transcript.get("url")
    return None


def iso_date(pub_date):
    """Convert an RSS date ("Thu, 03 Dec 2026 05:00:00 -0500") to ISO 8601."""
    if not pub_date:
        return None
    try:
        when = parsedate_to_datetime(pub_date)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        # "-0000" means "zone unknown"; Python returns a naive time. Call it UTC.
        when = when.replace(tzinfo=timezone.utc)
    return when.isoformat()


def duration_to_seconds(duration):
    """itunes:duration can be "3291", "54:51" or "1:12:09"; return seconds."""
    if not duration:
        return None
    try:
        seconds = 0
        for part in duration.strip().split(":"):
            seconds = seconds * 60 + int(float(part))
        return seconds
    except ValueError:
        return None


class _TextOnly(HTMLParser):
    """HTMLParser that keeps the text and drops the tags."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "br", "li", "div"):
            self.parts.append("\n")


def strip_html(text):
    """Turn HTML show notes into plain text with tidy whitespace."""
    if not text:
        return ""
    parser = _TextOnly()
    parser.feed(text)
    plain = html.unescape("".join(parser.parts))
    lines = [" ".join(line.split()) for line in plain.splitlines()]
    return "\n".join(line for line in lines if line)


def text_of(element, tag):
    """Stripped text of element's first <tag> child, or "" if missing."""
    found = element.find(tag)
    if found is None or found.text is None:
        return ""
    return found.text.strip()


def write_json(path, data):
    """Write data as pretty, UTF-8 JSON (readable in git diffs)."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def load_podcasts():
    """Read the hand-written list of podcasts from data/podcasts.json."""
    with open(PODCASTS_FILE, encoding="utf-8") as f:
        return json.load(f)


def download(url, path):
    """Download url to path and return the number of bytes saved.

    Writes to path + ".part" first and renames it only when the download is
    complete, so a crash never leaves a half-written feed.xml behind.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part_path = path + ".part"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        data = response.read()
    with open(part_path, "wb") as f:
        f.write(data)
    os.replace(part_path, path)
    return len(data)


def parse_args():
    """Read command-line options."""
    parser = argparse.ArgumentParser(
        description="Download podcast RSS feeds and parse them into episode lists.")
    parser.add_argument("--podcast", help="only this folder_name from podcasts.json")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    fetch_feeds(args.podcast)
    parse_feeds(args.podcast)
