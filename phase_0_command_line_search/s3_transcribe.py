"""Stage 3: turn each episode's VTT or audio into a transcript JSON.

For every episode in data/{folder_name}/episodes.json:
  - raw_transcripts/{filename}.vtt  -> parse the feed's VTT        (source "feed_vtt")
  - audio/{filename}.mp3|.m4a       -> run Whisper on it            (source "whisper")
Whisper only runs when there's no VTT. Both write the same shape to
transcripts/{filename}.json:
    {"filename": ..., "source": ..., "segments": [{"start", "end", "speaker", "text"}, ...]}
Every transcript starts with header segments (episode title and description,
speaker "Episode info", start = end = 0).

Runs in two passes: every VTT first (seconds), then Whisper (hours).
Finished transcripts are skipped, but their header is refreshed from
episodes.json, so a rerun picks up edited titles/descriptions with no Whisper.
Ctrl-C finishes the current episode, then stops (press it twice to quit now).

Run from the repo root (Whisper needs the project .venv):
    python3 phase_0_command_line_search/s3_transcribe.py --vtt-only
    .venv/bin/python phase_0_command_line_search/s3_transcribe.py --whisper-only --podcast practical-ai --limit 1
    caffeinate -i .venv/bin/python phase_0_command_line_search/s3_transcribe.py --whisper-only --podcast practical-ai
"""

import argparse
import html
import json
import os
import re
import signal
import sys
import textwrap
import time

PODCASTS_FILE = "data/podcasts.json"
DATA_DIR = "data"
LOG_FILE = "data/logs/s3_transcribe.log"

MAX_SEGMENT_CHARS = 300   # longer VTT cues / description lines are split
HEADER_SPEAKER = "Episode info"
AUDIO_EXTENSIONS = (".mp3", ".m4a")

# Whisper settings from the Phase 0 spec.
WHISPER_MODEL = "large-v3-turbo"

# Set by the Ctrl-C handler; checked between episodes.
stop_requested = False


def transcribe_all(args):
    """Run the VTT pass, then the Whisper pass, over every podcast."""
    signal.signal(signal.SIGINT, handle_ctrl_c)
    podcasts = load_podcasts()
    if args.podcast:
        podcasts = [p for p in podcasts if p["folder_name"] == args.podcast]
        if not podcasts:
            print(f"No podcast with folder_name '{args.podcast}' in {PODCASTS_FILE}")
            return

    if not args.whisper_only:
        for podcast in podcasts:
            run_pass(podcast, "vtt", args)
    if args.vtt_only:
        return
    whisper = None  # loaded only if some episode needs it
    for podcast in podcasts:
        if stop_requested:
            break
        whisper = run_pass(podcast, "whisper", args, whisper)


def run_pass(podcast, kind, args, whisper=None):
    """Make transcripts of one kind ("vtt" or "whisper") for one podcast.

    Returns the Whisper model (loaded on first use) so the next podcast
    can reuse it instead of loading it again.
    """
    folder = os.path.join(DATA_DIR, podcast["folder_name"])
    episodes_path = os.path.join(folder, "episodes.json")
    if not os.path.exists(episodes_path):
        print(f"Skipping {podcast['title']}: no {episodes_path} (run s1_discover.py first)")
        return whisper
    with open(episodes_path, encoding="utf-8") as f:
        episodes = json.load(f)

    counts = {"transcribed": 0, "header refreshed": 0, "already done": 0, "failed": 0}
    for episode in episodes:
        if stop_requested:
            break
        if args.limit is not None and counts["transcribed"] >= args.limit:
            break

        source_path = find_source(folder, episode["filename"], kind)
        if source_path is None:
            continue
        out_path = os.path.join(folder, "transcripts", episode["filename"] + ".json")

        if os.path.exists(out_path) and not args.force:
            changed = refresh_header(out_path, episode)
            counts["header refreshed" if changed else "already done"] += 1
            continue

        try:
            started = time.time()
            if kind == "vtt":
                body = parse_vtt(source_path)
                source = "feed_vtt"
            else:
                if whisper is None:
                    whisper = load_whisper()
                log(f"Whisper: {podcast['folder_name']} '{episode['title'][:60]}'")
                body = run_whisper(whisper, source_path)
                source = "whisper"
            write_transcript(out_path, episode, source, body)
            counts["transcribed"] += 1
            if kind == "whisper":
                minutes = (time.time() - started) / 60
                audio_min = (episode.get("duration_seconds") or 0) / 60
                log(f"  done in {minutes:.1f} min ({audio_min:.0f} min of audio, {len(body)} segments)")
        except Exception as error:
            log(f"  FAILED {episode['filename']} ({episode['title'][:60]}): {error}")
            counts["failed"] += 1

    if any(counts.values()):
        label = "VTT" if kind == "vtt" else "Whisper"
        print(f"{podcast['title']} [{label}]: " + ", ".join(f"{n} {what}" for what, n in counts.items()))
    return whisper


def find_source(folder, filename, kind):
    """Return the VTT or audio path this pass should use, or None.

    Whisper only runs when there's no VTT for the episode.
    """
    vtt_path = os.path.join(folder, "raw_transcripts", filename + ".vtt")
    if kind == "vtt":
        return vtt_path if os.path.exists(vtt_path) else None
    if os.path.exists(vtt_path):
        return None
    for extension in AUDIO_EXTENSIONS:
        audio_path = os.path.join(folder, "audio", filename + extension)
        if os.path.exists(audio_path):
            return audio_path
    return None


# ---------- VTT ----------

TIMING_LINE = re.compile(r"^\s*(\S+)\s+-->\s+(\S+)")
VOICE_TAG = re.compile(r"<v(?:\.[^\s>]*)?\s+([^>]*)>")


def parse_vtt(path):
    """Parse a WebVTT file into segments [{start, end, speaker, text}].

    A cue's speaker comes from its <v NAME> tag; a cue with no tag keeps the
    previous cue's speaker (it's almost always the same person still talking).
    Cues longer than MAX_SEGMENT_CHARS are split into sentences.
    """
    with open(path, encoding="utf-8-sig") as f:
        blocks = f.read().replace("\r\n", "\n").split("\n\n")

    segments = []
    speaker = None
    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip()]
        # The timing line is first, or second after an optional cue id.
        timing_index = next((i for i, line in enumerate(lines[:2]) if TIMING_LINE.match(line)), None)
        if timing_index is None:
            continue  # the WEBVTT header, NOTE or STYLE blocks
        match = TIMING_LINE.match(lines[timing_index])
        start, end = parse_timestamp(match.group(1)), parse_timestamp(match.group(2))

        raw_text = " ".join(lines[timing_index + 1:])
        voice = VOICE_TAG.search(raw_text)
        if voice:
            speaker = voice.group(1).strip()
        text = clean_cue_text(raw_text)
        if text:
            segments.extend(split_cue(start, end, speaker, text))
    return segments


def parse_timestamp(value):
    """Turn "HH:MM:SS.mmm" or "MM:SS.mmm" into seconds."""
    seconds = 0.0
    for part in value.split(":"):
        seconds = seconds * 60 + float(part)
    return round(seconds, 3)


def clean_cue_text(raw_text):
    """Drop VTT tags (<v ...>, <c>, <i>, inline timestamps) and unescape &amp; etc."""
    text = re.sub(r"<[^>]*>", "", raw_text)
    return " ".join(html.unescape(text).split())


def split_cue(start, end, speaker, text):
    """Split one cue into segments of at most MAX_SEGMENT_CHARS.

    Splits on sentence ends, packing whole sentences together. The cue's
    time is shared out by each piece's share of the characters, so pieces
    get different (estimated) start times instead of all the same one.
    """
    if len(text) <= MAX_SEGMENT_CHARS:
        return [{"start": start, "end": end, "speaker": speaker, "text": text}]

    pieces = pack(re.split(r"(?<=[.!?])\s+", text), MAX_SEGMENT_CHARS)
    total_chars = sum(len(p) for p in pieces)
    segments = []
    t = start
    for piece in pieces:
        piece_end = t + (end - start) * len(piece) / total_chars
        segments.append({"start": round(t, 3), "end": round(piece_end, 3),
                         "speaker": speaker, "text": piece})
        t = piece_end
    segments[-1]["end"] = end  # avoid rounding drift on the last piece
    return segments


def pack(sentences, limit):
    """Join sentences into pieces of at most `limit` characters.

    A single sentence longer than the limit is wrapped at word boundaries.
    """
    pieces = []
    current = ""
    for sentence in sentences:
        for part in textwrap.wrap(sentence, limit) or [""]:
            if current and len(current) + 1 + len(part) > limit:
                pieces.append(current)
                current = part
            else:
                current = f"{current} {part}".strip()
    if current:
        pieces.append(current)
    return pieces


# ---------- Whisper ----------

def load_whisper():
    """Load faster-whisper's large-v3-turbo for this machine.

    NVIDIA GPU: cuda + float16. Otherwise CPU + int8 on every core (int8 is
    the fastest CPU type; Macs have no GPU support in faster-whisper).
    Uses the cached model if there is one, so no network is needed.
    """
    import ctranslate2
    from faster_whisper import WhisperModel

    if ctranslate2.get_cuda_device_count() > 0:
        device, compute_type = "cuda", "float16"
    else:
        device, compute_type = "cpu", "int8"
    log(f"Loading Whisper {WHISPER_MODEL} on {device} ({compute_type})")
    options = dict(device=device, compute_type=compute_type, cpu_threads=os.cpu_count() or 0)
    try:
        return WhisperModel(WHISPER_MODEL, local_files_only=True, **options)
    except Exception:
        log("  model not cached yet, downloading it (~1.6 GB, once)")
        return WhisperModel(WHISPER_MODEL, **options)


def run_whisper(model, audio_path):
    """Transcribe one audio file into segments [{start, end, speaker, text}].

    Whisper doesn't tell speakers apart, so speaker is None.
    """
    whisper_segments, _info = model.transcribe(
        audio_path,
        language="en",
        vad_filter=True,
        condition_on_previous_text=False,
    )
    segments = []
    for s in whisper_segments:  # a generator: the work happens as we loop
        text = s.text.strip()
        if text:
            segments.append({"start": round(s.start, 2), "end": round(s.end, 2),
                             "speaker": None, "text": text})
    return segments


# ---------- Transcript files ----------

def make_header(episode):
    """The header segments: title, then the description in lines of at most 300 characters."""
    lines = [f"Podcast episode title: {episode['title']}"]
    description = (episode.get("description") or "").strip()
    if description:
        lines += textwrap.wrap(f"Podcast episode description: {description}", MAX_SEGMENT_CHARS)
    return [{"start": 0, "end": 0, "speaker": HEADER_SPEAKER, "text": line} for line in lines]


def write_transcript(path, episode, source, body):
    """Write header + body to path, via a .part file so a crash never leaves half a transcript."""
    transcript = {
        "filename": episode["filename"],
        "source": source,
        "segments": make_header(episode) + body,
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part_path = path + ".part"
    with open(part_path, "w", encoding="utf-8") as f:
        json.dump(transcript, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(part_path, path)


def refresh_header(path, episode):
    """Rebuild a finished transcript's header from episodes.json. Returns True if it changed."""
    with open(path, encoding="utf-8") as f:
        transcript = json.load(f)
    segments = transcript["segments"]
    body_start = 0
    while body_start < len(segments) and segments[body_start]["speaker"] == HEADER_SPEAKER:
        body_start += 1
    new_header = make_header(episode)
    if segments[:body_start] == new_header:
        return False
    write_transcript(path, episode, transcript["source"], segments[body_start:])
    return True


# ---------- Helpers ----------

def handle_ctrl_c(signum, frame):
    """First Ctrl-C: finish the current episode, then stop. Second: quit now."""
    global stop_requested
    if stop_requested:
        sys.exit("\nStopped.")
    stop_requested = True
    print("\nCtrl-C: finishing the current episode, then stopping (Ctrl-C again to quit now).")


def log(message):
    """Print a message and append it, timestamped, to data/logs/s3_transcribe.log."""
    print(message, flush=True)
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")


def load_podcasts():
    """Read the hand-written list of podcasts from data/podcasts.json."""
    with open(PODCASTS_FILE, encoding="utf-8") as f:
        return json.load(f)


def parse_args():
    """Read command-line options."""
    parser = argparse.ArgumentParser(description="Turn VTTs and audio into transcript JSON.")
    parser.add_argument("--podcast", help="only this folder_name from podcasts.json")
    parser.add_argument("--limit", type=int, help="stop after N new transcripts per podcast, per pass")
    parser.add_argument("--force", action="store_true", help="redo transcripts that already exist")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--whisper-only", action="store_true", help="skip the VTT pass")
    kind.add_argument("--vtt-only", action="store_true", help="skip the Whisper pass")
    return parser.parse_args()


if __name__ == "__main__":
    transcribe_all(parse_args())
