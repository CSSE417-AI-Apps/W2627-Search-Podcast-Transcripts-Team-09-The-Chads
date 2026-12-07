"""Stage 1: discover episodes.

Step 1, fetch_feeds(): download each podcast's RSS feed listed in
data/podcasts.json and save the server's exact bytes as
data/{folder_name}/feed.xml.

Step 2, parse_feeds(): not written yet. It will read only the saved
feed.xml files (no network) and write show.json and episodes.json.

Run from the repo root:
    py phase_0_command_line_search/s1_discover.py
    py phase_0_command_line_search/s1_discover.py --podcast practical-ai
"""

import argparse
import json
import os
import urllib.request

PODCASTS_FILE = "data/podcasts.json"
DATA_DIR = "data"

# Some podcast hosts reject Python's default User-Agent ("Python-urllib/3.x"),
# so we send a plain, generic one instead.
USER_AGENT = "podcast-transcript-search/0.1"
TIMEOUT_SECONDS = 60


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
    parser = argparse.ArgumentParser(description="Download podcast RSS feeds.")
    parser.add_argument("--podcast", help="only this folder_name from podcasts.json")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    fetch_feeds(args.podcast)
    # parse_feeds(args.podcast)  # next step
