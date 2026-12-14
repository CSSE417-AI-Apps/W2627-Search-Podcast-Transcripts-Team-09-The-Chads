"""Stage 3: turn each episode's VTT or audio into a transcript JSON.

For every episode in data/{folder_name}/episodes.json:
  - if transcripts/{filename}.json exists, only refresh its header from
    episodes.json (cheap, never re-transcribes)
  - else if raw_transcripts/{filename}.vtt exists, convert it (seconds)
  - else if audio/{filename}.mp3 or .m4a exists, run Whisper (minutes)

Every transcript has the same shape, whichever path made it:
    {"filename": ..., "source": "feed_vtt" or "whisper",
     "segments": [{"start": 0.0, "end": 0.0, "speaker": ..., "text": ...}, ...]}
It starts with header segments (title, then description) at 0:00, with
speaker "Episode info", so a search for an episode's topic can find it even
if nobody says the title out loud. No segment's text is over 300 characters.

Whisper uses the GPU (CUDA) when there is one, else the CPU (much slower).
Ctrl-C finishes the current episode, then stops; press it again to quit now.
Everything printed also goes to data/logs/s3_transcribe_{date-time}.log.

Run from the repo root (with the project's venv active):
    python phase_0_command_line_search/s3_transcribe.py --limit 3
    python phase_0_command_line_search/s3_transcribe.py --podcast the-impossible-state --whisper-only
"""

import argparse
import datetime
import html
import json
import os
import re
import signal
import sys
import time

PODCASTS_FILE = "data/podcasts.json"
DATA_DIR = "data"
LOG_DIR = "data/logs"
MAX_SEGMENT_CHARS = 300
HEADER_SPEAKER = "Episode info"

WHISPER_MODEL = "large-v3-turbo"
AUDIO_EXTENSIONS = (".mp3", ".m4a")

whisper_model = None   # loaded on first use, so a VTT-only run never loads it
stop_requested = False  # set by the first Ctrl-C
log_file = None


def transcribe_all(args):
    """Make or refresh the transcript of every episode of every podcast."""
    global log_file
    os.makedirs(LOG_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_file = open(os.path.join(LOG_DIR, f"s3_transcribe_{stamp}.log"), "a", encoding="utf-8")
    signal.signal(signal.SIGINT, handle_ctrl_c)

    podcasts = load_podcasts()
    if args.podcast:
        podcasts = [p for p in podcasts if p["folder_name"] == args.podcast]
        if not podcasts:
            log(f"No podcast with folder_name '{args.podcast}' in {PODCASTS_FILE}")
            return

    for podcast in podcasts:
        counts = transcribe_podcast(podcast, args)
        log(f"{podcast['title']}: " + ", ".join(f"{n} {what}" for what, n in counts.items()))
        if stop_requested:
            log("Stopped by Ctrl-C. Rerun the same command to continue where it left off.")
            break


def transcribe_podcast(podcast, args):
    """Handle one podcast's episodes and return counts of what happened."""
    folder = os.path.join(DATA_DIR, podcast["folder_name"])
    with open(os.path.join(folder, "episodes.json"), encoding="utf-8") as f:
        episodes = json.load(f)

    counts = {"from VTT": 0, "from Whisper": 0, "header refreshed": 0,
              "unchanged": 0, "no VTT or audio": 0}
    for episode in episodes:
        if stop_requested:
            break
        if args.limit is not None and counts["from VTT"] + counts["from Whisper"] >= args.limit:
            break
        filename = episode["filename"]
        out_path = os.path.join(folder, "transcripts", filename + ".json")
        vtt_path = os.path.join(folder, "raw_transcripts", filename + ".vtt")
        audio_path = find_audio(folder, filename)

        if os.path.exists(out_path) and not args.force:
            changed = refresh_header(out_path, episode)
            counts["header refreshed" if changed else "unchanged"] += 1
            continue

        if os.path.exists(vtt_path) and not args.whisper_only:
            body = parse_vtt(vtt_path)
            source = "feed_vtt"
        elif audio_path:
            log(f"  whisper: {episode['title'][:60]}")
            body = run_whisper(audio_path)
            source = "whisper"
        else:
            counts["no VTT or audio"] += 1
            continue

        transcript = {"filename": filename, "source": source,
                      "segments": make_header(episode) + body}
        write_json(out_path, transcript)
        counts["from VTT" if source == "feed_vtt" else "from Whisper"] += 1
        if source == "feed_vtt":
            log(f"  feed_vtt: {episode['title'][:60]} ({len(body)} segments)")
    return counts


def find_audio(folder, filename):
    """Path of the episode's downloaded audio, or None.

    Only exact names match, so a half-downloaded "{filename}.mp3.part"
    from an interrupted s2 run is never transcribed.
    """
    for extension in AUDIO_EXTENSIONS:
        path = os.path.join(folder, "audio", filename + extension)
        if os.path.exists(path):
            return path
    return None


def run_whisper(audio_path):
    """Transcribe one audio file with Whisper and return its segments.

    Settings from CLAUDE.md: vad_filter skips silence and music (fewer
    made-up words), and condition_on_previous_text=False stops one mistake
    from repeating through the rest of the episode. Whisper doesn't know
    who is speaking, so speaker is None.
    """
    model = load_whisper()
    started = time.time()
    pieces, info = model.transcribe(audio_path, language="en", vad_filter=True,
                                    condition_on_previous_text=False)
    segments = []
    for piece in pieces:  # pieces is a generator: the real work happens in this loop
        text = piece.text.strip()
        if text:
            segments.extend(split_segment(piece.start, piece.end, None, text))
    took = time.time() - started
    log(f"    {info.duration / 60:.1f} min of audio in {took / 60:.1f} min "
        f"({info.duration / took:.1f}x real time), {len(segments)} segments")
    return segments


def load_whisper():
    """Load the Whisper model the first time it's needed, on the GPU if possible."""
    global whisper_model
    if whisper_model is None:
        add_windows_cuda_dlls()
        import ctranslate2
        from faster_whisper import WhisperModel  # imported here: slow, and only Whisper needs it

        if ctranslate2.get_cuda_device_count() > 0:
            device, compute_type = "cuda", "float16"
        else:
            device, compute_type = "cpu", "int8"
        log(f"Loading Whisper {WHISPER_MODEL} on {device} ({compute_type}). "
            "The first time, this downloads about 1.6 GB.")
        whisper_model = WhisperModel(WHISPER_MODEL, device=device, compute_type=compute_type)
    return whisper_model


def add_windows_cuda_dlls():
    """On Windows, let CTranslate2 find cublas64_12.dll for the GPU.

    The DLL comes from the nvidia-cublas-cu12 pip package (requirements.txt)
    and sits in site-packages/nvidia/cublas/bin, where Windows doesn't look
    by default. Does nothing on macOS or if the package isn't installed.
    """
    if sys.platform != "win32":
        return
    try:
        import nvidia.cublas
    except ImportError:
        return
    for package_dir in nvidia.cublas.__path__:
        bin_dir = os.path.join(package_dir, "bin")
        if os.path.isdir(bin_dir):
            os.add_dll_directory(bin_dir)
            os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]


def handle_ctrl_c(signum, frame):
    """First Ctrl-C: finish the current episode, then stop. Second: quit now."""
    global stop_requested
    if stop_requested:
        raise KeyboardInterrupt
    stop_requested = True
    log("\nCtrl-C: finishing the current episode, then stopping (Ctrl-C again to quit now).")


def log(message):
    """Print a message and append it to this run's log file."""
    print(message, flush=True)
    if log_file:
        log_file.write(message + "\n")
        log_file.flush()


def parse_vtt(path):
    """Read a WebVTT file and return its cues as segments.

    A cue looks like:
        00:01:02.560 --> 00:01:12.719
        <v Daniel>Welcome to another episode...
    The <v NAME> tag gives the speaker. A cue with no <v> tag keeps the
    previous cue's speaker (in our feeds it's the same person still talking).
    Long cues are split into pieces of at most 300 characters.
    """
    with open(path, encoding="utf-8-sig") as f:  # utf-8-sig drops a BOM if present
        blocks = f.read().replace("\r\n", "\n").split("\n\n")

    segments = []
    speaker = None
    for block in blocks:
        lines = block.strip().split("\n")
        # The timing line is the one with "-->". Blocks without one (the
        # WEBVTT line, NOTE and STYLE blocks) aren't cues. A cue may also
        # have an ID line before its timing line, which this skips.
        timing = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing is None:
            continue
        start_text, end_text = lines[timing].split("-->")
        start = vtt_seconds(start_text)
        end = vtt_seconds(end_text.split()[0])  # drop cue settings like "align:start"

        text = " ".join(lines[timing + 1:])
        voice = re.match(r"<v(?:\.[^\s>]*)?\s+([^>]+)>", text)
        if voice:
            speaker = voice.group(1).strip()
        text = html.unescape(re.sub(r"<[^>]+>", "", text))  # drop tags, decode &amp;
        text = " ".join(text.split())
        if text:
            segments.extend(split_segment(start, end, speaker, text))
    return segments


def vtt_seconds(timestamp):
    """'01:02:03.500' or '02:03.500' -> seconds as a float."""
    seconds = 0.0
    for part in timestamp.strip().split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def make_header(episode):
    """The header segments at 0:00: the episode's title, then its description."""
    header = [segment(0, 0, HEADER_SPEAKER, f"Podcast episode title: {episode['title']}")]
    description = episode.get("description") or ""
    paragraphs = [line for line in description.split("\n") if line.strip()]
    for i, paragraph in enumerate(paragraphs):
        if i == 0:
            paragraph = "Podcast episode description: " + paragraph
        for piece in split_text(paragraph):
            header.append(segment(0, 0, HEADER_SPEAKER, piece))
    return header


def refresh_header(path, episode):
    """Rebuild an existing transcript's header from episodes.json.

    Lets a fixed title or description reach every transcript without
    re-running Whisper. Returns True if the file changed.
    """
    with open(path, encoding="utf-8") as f:
        transcript = json.load(f)
    body = [s for s in transcript["segments"] if s["speaker"] != HEADER_SPEAKER]
    segments = make_header(episode) + body
    if segments == transcript["segments"]:
        return False
    transcript["segments"] = segments
    write_json(path, transcript)
    return True


def split_segment(start, end, speaker, text):
    """Split one timed piece of speech into segments of at most 300 characters.

    Used for both VTT cues and Whisper segments. We only know when the whole
    piece starts and ends, so each part's times are estimated in proportion
    to its length (a part with 40% of the characters gets 40% of the time).
    """
    pieces = split_text(text)
    total_chars = sum(len(p) for p in pieces)
    segments = []
    t = start
    for i, piece in enumerate(pieces):
        piece_end = end if i == len(pieces) - 1 else t + (end - start) * len(piece) / total_chars
        segments.append(segment(t, piece_end, speaker, piece))
        t = piece_end
    return segments


def split_text(text, max_chars=MAX_SEGMENT_CHARS):
    """Split text into pieces of at most max_chars, at sentence ends if possible.

    Sentences are packed together while they fit. A single sentence that is
    still too long is cut at the last space before the limit.
    """
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    pieces = []
    current = ""
    for sentence in sentences:
        while len(sentence) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            cut = sentence.rfind(" ", 0, max_chars)
            if cut <= 0:
                cut = max_chars
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > max_chars:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


def segment(start, end, speaker, text):
    """One transcript segment, with times rounded to milliseconds."""
    return {"start": round(start, 3), "end": round(end, 3), "speaker": speaker, "text": text}


def write_json(path, data):
    """Write JSON via a .part file, renamed only when complete, with "\\n"
    line endings on every OS (clean git diffs; transcripts are committed)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part_path = path + ".part"
    with open(part_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(part_path, path)


def load_podcasts():
    """Read the hand-written list of podcasts from data/podcasts.json."""
    with open(PODCASTS_FILE, encoding="utf-8") as f:
        return json.load(f)


def parse_args():
    """Read command-line options."""
    parser = argparse.ArgumentParser(description="Make transcript JSON from VTT or audio.")
    parser.add_argument("--podcast", help="only this folder_name from podcasts.json")
    parser.add_argument("--limit", type=int, help="stop after N new transcripts per podcast")
    parser.add_argument("--force", action="store_true", help="remake transcripts that exist")
    parser.add_argument("--whisper-only", action="store_true",
                        help="only episodes that need Whisper (skip VTT conversion)")
    return parser.parse_args()


if __name__ == "__main__":
    transcribe_all(parse_args())
