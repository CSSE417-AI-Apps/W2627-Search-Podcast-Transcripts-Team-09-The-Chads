# Decisions

Choices a teammate might otherwise undo, and why. Add new ones at the bottom.

- **Podcasts:** Tech Won't Save Us (rhys14), Practical AI (evmyclipz) and The Impossible State (rhit-has), one Lab 0 proposal from each of us. Two have VTT in their feeds; The Impossible State is audio only, so it tests the Whisper path (~87 h of audio, ~5 h of Whisper).
- **Parsing:** standard library (`urllib` + `xml.etree`), no feedparser, so the XML stays visible.
- **Transcripts:** VTT only. The feed's JSON is word-level and 10× bigger; HTML has no timestamps.
- **Episode files are named by a hash of the guid, not a slug of the title.** A hash of the guid is the same on every run with no saved state, so an edited or repeated title can't attach a transcript to the wrong episode. The cost: you can't tell which episode a file is from its name; look up `filename` in `episodes.json`. If a podcast moves hosts and its guids change, its episodes get new filenames and need transcribing again.
- **Audio keeps its original format** (`.mp3` or `.m4a`); `audio_type` tells `s2_download.py` the extension.
- **Discovery saves the raw feed.** `s1_discover.py` first saves each feed as `feed.xml` (the server's exact bytes, committed), then parses that file. Git diffs show what changed in a feed, teammates parse identical input, and parsing can be rerun without the network. It is one script with two functions, not two scripts and no flag: comment out `fetch_feeds()` to only re-parse.
- **`podcasts.json` uses `folder_name`, with no `enabled` field.** `show.json` has no folder name because the folder already says it.
- **Scripts run by path from the repo root** (`python phase_0_command_line_search/s4_chunk.py`), not `python -m`, so the VS Code Run button works.
- **Gemini is a "librarian":** it points listeners to where to listen, not what the answer is.
- **Whisper is `faster-whisper`** with `large-v3-turbo`, and only runs when a feed has no VTT.
- **Chunks are 500 characters (100 overlap) and 1000 (150 overlap).** Characters, not tokens. Both sizes are indexed so we can compare them.
- **Practical AI: only the 79 episodes with VTT (#305–#383).** The older ~300 episodes have Markdown transcripts on GitHub with no timestamps, so they can't jump to the moment; transcribing them would be ~230 h of audio (~14 h of Whisper). Tech Won't Save Us (~340) plus these 79 already passes the 200+ episode target, and The Impossible State covers the Whisper path. We can Whisper the older episodes later if we want more coverage. Practical AI has `"transcripts": "vtt_only"` in `podcasts.json`, so `s2_download.py` skips its episodes without a VTT instead of downloading their audio. The setting is in the data, not a flag, so a plain run can't download audio we don't want.
- **VTT cues with no `<v NAME>` tag keep the previous cue's speaker** (in Practical AI they're the same person still talking, e.g. "Now, onto the show."). Tech Won't Save Us's `SPEAKER_00`-style labels are kept as-is: they still separate who's talking.
- **Cues over 300 characters are split into sentences, and the cue's time is shared out by character count**, so each piece gets its own (estimated) start time instead of all pieces pointing at the same second.
- **Whisper on a Mac runs on the CPU** (`int8`, every core): faster-whisper has no Apple GPU support. On Rohan's M5 that's ~5.8× realtime, ~13 h for Practical AI's 100 episodes. Batched mode was barely faster and merged segments into much longer ones, which hurts jump-to-the-moment, so we don't use it. `requirements.txt` pins `av==18.1.1` because PyAV 19 breaks faster-whisper 1.2.1.
- **Whisper is split by podcast, each run on its owner's machine:** Rohan does Practical AI's 100, Elijah does The Impossible State (167), Rhys does Tech Won't Save Us's 1 episode with no VTT. Transcripts are committed, and each podcast has its own folder, so the three runs never conflict.
