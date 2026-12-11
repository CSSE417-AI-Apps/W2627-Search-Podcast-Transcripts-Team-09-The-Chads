# Phase 0: Command-line podcast search

Working notes for Phase 0. The root `CLAUDE.md` has the folder and file names, data layout and pipeline conventions; this file adds the stage-by-stage details.

Goal: `python phase_0_command_line_search/s6_search.py "energy and water use of data centers"` returns the right episodes **and the right minute**, with a link that plays from there.

## Stages

Run every stage from the repo root by path (`python phase_0_command_line_search/s1_discover.py`). All of them skip finished work, and take `--limit N`, `--force` and `--podcast FOLDER_NAME` where they make sense.

| Script | Reads | Writes | Notes |
|---|---|---|---|
| `s1_discover.py` | `data/podcasts.json`, RSS feeds | `data/{folder_name}/feed.xml`, `show.json`, `episodes.json` | Cheap. Two steps: `fetch_feeds()` saves each feed, then `parse_feeds()` parses the saved file. Always rewrites its outputs; filenames come out the same because they're hashes of the guid. |
| `s2_download.py` | `episodes.json` | `raw_transcripts/{filename}.vtt` or `audio/{filename}.{mp3,m4a}` | Skip if `transcripts/{filename}.json` exists. VTT if `vtt_url`, else audio (extension from `audio_type`). No `audio_url`: warn, count, continue. A podcast with `"transcripts": "vtt_only"` in `podcasts.json` never downloads audio. Also `--audio-only`, `--transcripts-only`. |
| `s3_transcribe.py` | raw VTT or audio | `transcripts/{filename}.json` | The slow one. Also `--whisper-only` and `--vtt-only`. Rerunning refreshes every transcript's header from `episodes.json` (no Whisper). See **Running s3** below. |
| `s4_chunk.py` | `transcripts/` | `chunks/{size}/{filename}.json` | `--size 500` or `1000`. Seconds for everything. |
| `s5_index.py` | `chunks/{size}/`, `episodes.json` | `data/chromadb/`, collection `chunks_{size}` | ~10 min for 70k chunks on CPU. `--force` deletes and rebuilds the collection. |
| `s6_search.py` | ChromaDB | terminal | See below. |

Use only the standard library where we can: `urllib` and `xml.etree.ElementTree` for feeds, plain Python for chunking.

## Details that are easy to get wrong

**s1**
- `fetch_feeds()` saves each feed as `data/{folder_name}/feed.xml`, the server's exact bytes. `parse_feeds()` reads only those saved files (no network), so to re-parse without downloading, comment out `fetch_feeds()`.
- Each episode's `filename` is the guid hash from the root `CLAUDE.md`. It names every file for that episode in every later stage.
- Skip episodes with a missing or duplicate guid, and print a warning for each.
- Descriptions are stored as plain text (HTML stripped).
- `vtt_url` comes from `<podcast:transcript type="text/vtt">`; it is `null` when absent. Only VTT is supported (not SRT, JSON, HTML or plain text) unless we decide to add a converter.
- `audio_type` matters: some feeds serve `.m4a`, not `.mp3`.

**s3**
- Output: `{filename, source, segments: [{start, end, speaker, text}]}`, where `source` is `feed_vtt` or Whisper. Both paths produce the identical shape; nothing downstream knows which was used.
- VTT: keep speaker names from `<v NAME>`; split long cues into sentences of at most 300 characters.
- Whisper only runs when there's no VTT: `faster-whisper`, `large-v3-turbo`, `language="en"`, `vad_filter=True`, `condition_on_previous_text=False`. `speaker` is `null`. Pick the device for the machine running it (`device="cuda"`, `compute_type="float16"` on an NVIDIA GPU; otherwise CPU).
- Header first: `Podcast episode title: …`, then `Podcast episode description: …` (long descriptions split into lines of at most 300 characters), speaker `Episode info`, `start = end = 0`.
- Ctrl-C finishes the current episode, then stops.
- Benchmark a few episodes with `--limit` before a full run, then hand the full-run command to a human; it can take a day. Put logs in `data/logs/`.

## Running s3 (who runs what, and how)

Whisper is split by podcast. Each owner runs it on their own machine and commits only their podcast's `transcripts/` folder:

| Podcast | Owner | VTT pass | Whisper pass |
|---|---|---|---|
| Practical AI | evmyclipz | 79 episodes | 100 episodes (2023-01-03 to 2025-02-24) |
| Tech Won't Save Us | rhys14 | 373 episodes | 1 episode |
| The Impossible State | rhit-has | none | 167 episodes |

**Always pass `--podcast <your folder_name>`.** Without it, s3 writes into every podcast's folder, and the other folders belong to teammates. Never edit or commit another owner's `transcripts/`.

Steps, from the repo root:

1. **Get your audio** (gitignored, so each person downloads their own): `s2_download.py --podcast <folder_name> --audio-only`. Add `caffeinate -i` in front on a Mac for long downloads.
2. **Make the venv once.** Whisper needs `faster-whisper`; the VTT pass needs only the standard library.
   - macOS: `python3 -m venv .venv`, then `.venv/bin/python -m pip install -r requirements.txt`
   - Windows: `py -m venv .venv`, then `.venv\Scripts\python -m pip install -r requirements.txt`
   - `requirements.txt` pins `av==18.1.1`: PyAV 19 makes faster-whisper fail with `TypeError: ... 'metadata_errors'`. Don't unpin it.
3. **VTT pass** (seconds): `python3 phase_0_command_line_search/s3_transcribe.py --vtt-only --podcast <folder_name>` (Windows: `py ...`).
4. **Test Whisper on one episode:** `<venv python> phase_0_command_line_search/s3_transcribe.py --whisper-only --podcast <folder_name> --limit 1`. The first run downloads the model (~1.6 GB) and needs network; after that it runs offline. Check the printed time and the new `transcripts/*.json`.
5. **Full Whisper run:** give the human this command; don't start it yourself.
   - macOS: `caffeinate -i .venv/bin/python phase_0_command_line_search/s3_transcribe.py --whisper-only --podcast <folder_name>`
   - Windows: `.venv\Scripts\python phase_0_command_line_search\s3_transcribe.py --whisper-only --podcast <folder_name>`. Windows has no `caffeinate`, so set Power & sleep to "Never" while it runs.
6. **Commit** `data/<folder_name>/transcripts/` and open a PR. Transcripts are committed (about 64 KB each); audio never is.

What to expect:
- **Device is picked automatically:** NVIDIA GPU means `cuda` + `float16`, anything else means CPU + `int8` on every core. A Mac always uses the CPU (faster-whisper has no Apple GPU support). On an M5 that's about 6× realtime: a 37-minute episode takes about 6 minutes, and The Impossible State's ~87 h takes about 15 h.
- **NVIDIA GPU:** CUDA 12 and cuDNN 9 must be installed. If they're missing, it fails with a missing-DLL or library error instead of falling back to the CPU. Install them, or run on a machine without a GPU.
- **Stopping and resuming:** Ctrl-C finishes the current episode, then stops (press it twice to quit at once). Rerunning the same command skips finished episodes, so stopping costs at most one episode.
- **Progress:** `data/logs/s3_transcribe.log` (gitignored) has one line per episode with its time.
- **Odd episodes:** a few Impossible State MP3s are 2-second placeholders. They come out as header-only transcripts, which is expected.
- **Long segments:** Whisper segments can run past 300 characters. The 300-character split is for VTT cues only.

**s4**
- `chunk_segments(segments, size, overlap)` returns `(first, last)` segment-index pairs: add whole segments until the next would pass `size`, then back up about `overlap` characters of whole segments.
- Sizes are characters, not tokens. Overlap: 100 for size 500, 150 for size 1000.
- The header is chunked on its own, so chunk `000` never mixes title and talk.
- Chunk: `{id, folder_name, filename, text, start, end, segment_first, segment_last}`, `id = {folder_name}/{filename}/{NNN}`.

**s5**
- `chromadb.PersistentClient(path="data/chromadb")`, `get_or_create_collection("chunks_{size}", configuration={"hnsw": {"space": "cosine"}})`. Use Chroma's built-in `all-MiniLM-L6-v2` (ONNX; no PyTorch).
- Skip an episode if its first chunk ID is already in the collection.
- Metadata per chunk: `folder_name, filename, start, end, title, date, audio_url`. Scalars only.

**s6**
- Flags: `-k 5`, `--podcast`, `--filename`, `--size`, `--distinct/--no-distinct` (`argparse.BooleanOptionalAction`, never `type=bool`). No query: interactive loop.
- Distinct (default): query 10× `k`, keep the best chunk per episode.
- `search()` returns plain dicts (`text, similarity, folder_name, title, filename, start, play_url, …`) so Phase 1 can copy it and return them as JSON. `play_url = audio_url + "#t=" + int(start)`.
- `similarity = 1 − distance`. Don't compare scores across the two collections; compare whether results are right.

## Done means

- 2+ podcasts, 200+ episodes of timestamped text, both chunk sizes indexed.
- Five questions we wrote, run against both sizes, with notes on which size wins and why.
- A running list of search misses (queries that should have worked). It becomes the evaluation set in Lab 2.
