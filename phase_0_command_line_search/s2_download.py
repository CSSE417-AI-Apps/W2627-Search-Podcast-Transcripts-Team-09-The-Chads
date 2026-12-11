"""Stage 2: download each episode's VTT transcript or audio.

For every episode in data/{folder_name}/episodes.json:
  - skip it if stage 3 already made transcripts/{filename}.json
  - if it has a vtt_url, save the VTT as raw_transcripts/{filename}.vtt
  - otherwise save the audio as audio/{filename}.mp3 (or .m4a), for Whisper
A podcast marked "transcripts": "vtt_only" in data/podcasts.json never
downloads audio: its episodes without a VTT are skipped. A podcast with
"audio_since": "YYYY-MM-DD" only downloads audio for episodes on or after
that date (episodes with a VTT are unaffected).

Files that are already downloaded are skipped, so rerunning after a crash
or Ctrl-C picks up where it left off. Both output folders are gitignored.

Run from the repo root:
    py phase_0_command_line_search/s2_download.py --limit 3
    py phase_0_command_line_search/s2_download.py --transcripts-only
    caffeinate -i python3 phase_0_command_line_search/s2_download.py --audio-only
"""

import argparse
import json
import os
import time
import urllib.request

PODCASTS_FILE = "data/podcasts.json"
DATA_DIR = "data"

# Same generic User-Agent as s1: some hosts reject Python's default one.
USER_AGENT = "podcast-transcript-search/0.1"
TIMEOUT_SECONDS = 60
CHUNK_BYTES = 1024 * 1024  # read audio 1 MB at a time instead of all at once

# Maps an RSS enclosure type to the file extension we save it with.
AUDIO_EXTENSIONS = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
}


def download_all(args):
    """Download VTTs and/or audio for every podcast in podcasts.json."""
    podcasts = load_podcasts()
    if args.podcast:
        podcasts = [p for p in podcasts if p["folder_name"] == args.podcast]
        if not podcasts:
            print(f"No podcast with folder_name '{args.podcast}' in {PODCASTS_FILE}")
            return

    for podcast in podcasts:
        counts = download_podcast(podcast, args)
        print(f"{podcast['title']}: " + ", ".join(f"{n} {what}" for what, n in counts.items()))


def download_podcast(podcast, args):
    """Download one podcast's files and return counts of what happened."""
    folder = os.path.join(DATA_DIR, podcast["folder_name"])
    episodes_path = os.path.join(folder, "episodes.json")
    if not os.path.exists(episodes_path):
        print(f"Skipping {podcast['title']}: no {episodes_path} (run s1_discover.py first)")
        return {}
    with open(episodes_path, encoding="utf-8") as f:
        episodes = json.load(f)

    vtt_only = podcast.get("transcripts") == "vtt_only"
    audio_since = podcast.get("audio_since")  # "YYYY-MM-DD" or None
    counts = {"downloaded": 0, "already had": 0, "skipped": 0, "failed": 0}
    print(f"{podcast['title']}: {len(episodes)} episodes"
          + (" (VTT only, no audio)" if vtt_only else "")
          + (f" (audio only since {audio_since})" if audio_since else ""))

    for episode in episodes:
        if args.limit is not None and counts["downloaded"] >= args.limit:
            break

        url, path = choose_download(folder, episode, vtt_only, audio_since, args)
        if url is None:
            counts["skipped"] += 1
            continue
        if os.path.exists(path) and not args.force:
            counts["already had"] += 1
            continue

        print(f"  {episode['title'][:70]}")
        try:
            size = download(url, path)
            print(f"    saved {path} ({size / 1e6:.1f} MB)")
            counts["downloaded"] += 1
        except Exception as error:
            print(f"    FAILED: {error}")
            counts["failed"] += 1
        time.sleep(0.2)  # be polite to the podcast's server
    return counts


def choose_download(folder, episode, vtt_only, audio_since, args):
    """Return (url, path) to download for this episode, or (None, None) to skip it.

    The rules: done if stage 3 already made the transcript; otherwise the
    VTT if there is one; otherwise the audio (unless the podcast is
    vtt_only, the episode is older than audio_since, or a flag says to
    skip that kind of file).
    """
    filename = episode["filename"]
    transcript = os.path.join(folder, "transcripts", filename + ".json")
    if os.path.exists(transcript) and not args.force:
        return None, None

    if episode["vtt_url"]:
        if args.audio_only:
            return None, None
        return episode["vtt_url"], os.path.join(folder, "raw_transcripts", filename + ".vtt")

    if vtt_only or args.transcripts_only:
        return None, None
    # ISO dates compare correctly as strings: "2022-12-13" < "2023-01-01".
    if audio_since and episode["date"][:10] < audio_since:
        return None, None
    if not episode["audio_url"]:
        print(f"  WARNING: no audio_url, skipping '{episode['title']}'")
        return None, None
    extension = AUDIO_EXTENSIONS.get(episode["audio_type"], ".mp3")
    return episode["audio_url"], os.path.join(folder, "audio", filename + extension)


def download(url, path):
    """Stream url to path and return the number of bytes saved.

    Writes to path + ".part" and renames it only when the download is
    complete, so an interrupted download never looks finished.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part_path = path + ".part"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    size = 0
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response, \
            open(part_path, "wb") as f:
        while True:
            chunk = response.read(CHUNK_BYTES)
            if not chunk:
                break
            f.write(chunk)
            size += len(chunk)
    os.replace(part_path, path)
    return size


def load_podcasts():
    """Read the hand-written list of podcasts from data/podcasts.json."""
    with open(PODCASTS_FILE, encoding="utf-8") as f:
        return json.load(f)


def parse_args():
    """Read command-line options."""
    parser = argparse.ArgumentParser(description="Download each episode's VTT or audio.")
    parser.add_argument("--podcast", help="only this folder_name from podcasts.json")
    parser.add_argument("--limit", type=int, help="stop after N new downloads per podcast")
    parser.add_argument("--force", action="store_true", help="download again even if the file exists")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--transcripts-only", action="store_true", help="only VTTs, no audio")
    kind.add_argument("--audio-only", action="store_true", help="only audio, no VTTs")
    return parser.parse_args()


if __name__ == "__main__":
    download_all(parse_args())
