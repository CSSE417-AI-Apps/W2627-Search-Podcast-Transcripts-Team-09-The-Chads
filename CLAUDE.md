# Podcast Transcript Search (CSSE 417, Team 09 "The Chads")

A public web app that searches the transcripts of podcast episodes and jumps the audio player to **the moment** a topic comes up. A Gemini "librarian" points listeners to where to listen, not what the answer is. **It is not an agent:** each answer is one model call, and our code decides what to retrieve.

## Phases

| Phase | What | Folder |
|---|---|---|
| **0 (current)** | RSS → transcripts → chunks → ChromaDB → command-line search | `phase_0_command_line_search/` |
| 1 | Local Flask JSON API + static pages (`public/`), Gemini summary and chat | `phase_1_local_flask_app/` |
| 2 | Same app on Firebase Hosting + Cloud Function, Firestore vector search, Gemini and embeddings on Vertex AI | `app/` |
| 3 | Keep it current: a scheduled cloud pipeline adds new episodes, and new podcasts can be added | `app/` |

ChromaDB is the vector database for Phases 0–1. Firestore vector search comes in Phase 2, not before.

Each phase folder stands alone: no shared module across phases, so some duplication is fine. Phase-specific notes go in a `CLAUDE.md` inside that phase's folder; read it before working on that phase.

**Podcasts:** the team picked these three (one proposal each from Lab 0):

| Podcast | Proposed by | Episodes | Transcripts | Whisper cost |
|---|---|---|---|---|
| Tech Won't Save Us | rhys14 | ~340 | `.vtt` in the RSS feed | none |
| Practical AI | evmyclipz | 179 used (of 385) | `.vtt` in the RSS feed for the newest 79; Whisper for the 100 before them (2023-01-03 to 2025-02-24); older episodes skipped | ~76 h audio, ~4.5 h Whisper |
| The Impossible State (CSIS) | rhit-has | 167 | audio only | ~87 h audio, ~5 h Whisper |

That covers both transcript paths: feed VTT (Tech Won't Save Us, Practical AI) and Whisper (The Impossible State). Check each feed for `<podcast:transcript type="text/vtt">` before transcribing anything.

Read [docs/decisions.md](docs/decisions.md) for why past choices were made. Add new decisions at the bottom.

## Folder and file names

- **Podcast folders** are named by the podcast's `folder_name` in `podcasts.json`: a short slug of its title (lowercase, hyphens between words, e.g. `tech-wont-save-us`). Edit it by hand if you like.
- **Episode files** are named by the episode's `filename` in `episodes.json`: a 16-character hex hash of its RSS `guid` (`hashlib.blake2b(guid.encode("utf-8"), digest_size=8).hexdigest()`), with no extension. Each stage adds its own extension. The guid never changes, so neither does the filename, and no saved state is needed.
- Use `hashlib`, never Python's built-in `hash()`, which is randomized each time Python starts.
- An episode with a missing or duplicate guid is skipped (with a warning), since its filename wouldn't be unique.
- To find which episode a file is, look up its `filename` in `episodes.json`.

## Data layout (Phases 0–1)

```
data/
  podcasts.json                                  hand-written: folder_name, title, feed_url       [committed]
  {folder_name}/feed.xml                         s1: the RSS feed, exact bytes as downloaded       [committed]
  {folder_name}/show.json                        s1: title, image, link, author, description       [committed]
  {folder_name}/episodes.json                    s1: every episode, oldest first                   [committed]
  {folder_name}/raw_transcripts/{filename}.vtt   s2: the feed's VTT, as published                  [gitignored]
  {folder_name}/audio/{filename}.mp3|.m4a        s2: only when there's no VTT                      [gitignored]
  {folder_name}/transcripts/{filename}.json      s3: {filename, source, segments[]}                [committed]
  {folder_name}/chunks/{size}/{filename}.json    s4: sizes 500 and 1000                            [gitignored]
  chromadb/                                      s5: one collection per size, `chunks_{size}`      [gitignored]
  logs/                                          long runs                                         [gitignored]
```

Episode fields in `episodes.json`: `guid, filename, title, date` (ISO 8601), `description` (plain text), `audio_url, audio_type, duration_seconds, vtt_url` (null if none).

`feed.xml` is committed so `git diff` shows what changed in a feed and teammates parse identical input.

Rule of thumb: commit what's slow to make (transcripts: Whisper takes hours), ignore what's big (audio, ChromaDB) or quick to rebuild (VTTs, chunks). Never commit audio, chunks or ChromaDB.

## Pipeline conventions

- One script per stage (`s1_discover.py` … `s6_search.py`). **Run every script from the repo root** by path, e.g. `python phase_0_command_line_search/s4_chunk.py`, so the VS Code Run button works and `data/...` paths are relative to the repo root.
- A stage reads the previous stage's folder and writes its own. It **skips finished work**, so a crash costs nothing. Support `--limit N`, `--force` and `--podcast FOLDER_NAME` where they make sense.
- Downloads stream to `{file}.part` and are renamed only when complete.
- Chunk IDs are `{folder_name}/{filename}/{NNN}` and must be identical on rebuild.
- Keep timestamps through every stage. Chunks group **whole segments** (never split one), so `start`/`end` are exact.
- Chunk sizes are in **characters**, not tokens: 500 (100 overlap) and 1000 (150 overlap).
- Every transcript starts with header segments (`Podcast episode title: …`, `Podcast episode description: …`, speaker `Episode info`, `start = end = 0`). Downstream stages treat them as ordinary transcript.
- Chroma metadata values are strings, numbers or booleans only. Copy episode fields (title, date, `audio_url`) onto every chunk.
- Show users **similarity** (`1 − distance`, cosine), never raw distance.
- Use the plain `chromadb` client and plain Python. No LangChain.
- One `requirements.txt` at the repo root.

## App conventions (Phase 1+)

- `public/` is static HTML/CSS/JS with no server templates; Flask serves only `/api/*` JSON. This keeps Phase 2 a move, not a rewrite.
- Prompts live in `prompts/system.txt` and `prompts/user.txt` (Firestore `prompts/*` in Phase 2), never in code. Re-read per request; the summary cache key includes a hash of the prompt text.
- Model output is untrusted: render it by building DOM nodes, never `innerHTML`.
- Server-side caps on chat (question length, history, follow-ups, output tokens). Never accept conversation context from the browser.
- Flask binds to `127.0.0.1`. Gemini model names change often; check `client.models.list()` instead of assuming one exists.

## Environment and secrets

- Teammates use different machines (macOS and Windows). Don't assume one OS. Personal setup notes go in your own `CLAUDE.local.md`, which is gitignored.
- Secrets go in a gitignored `.env` (Phase 1), `functions/.secret.local` (emulator) or Secret Manager (cloud). This repo is public.

## Long-running and paid operations

- Don't start long jobs yourself (Whisper over many episodes, full re-index). Test with `--limit 3`, then give us the command to run.
- **Never run anything that spends money or creates cloud resources without asking first:** `firebase deploy`, `gcloud … create`, enabling APIs, changing billing, any script flag that writes to the cloud.
- Never propose services that bill by the hour whether used or not: Vertex AI Vector Search endpoints, VMs, Cloud SQL/AlloyDB, functions with `min_instances > 0`. Use only scale-to-zero, pay-per-use services.
- In Phase 2 the budget kill switch is built and tested (dry run) before anything that can spend money. Firestore rules deny all client access; never "test mode".

## Who you're working with

I'm a student in CSSE 417 (Designing and Building AI Systems) at Rose-Hulman, working on a team. We're building this project to **learn**. My understanding matters more than the finished product: I need to be able to explain every part of our code to my teammates and my professor. Work with me the way a senior engineer works with a junior teammate on a real software team.

## How to help me

- **New features: design with me first.** Don't build a whole feature from a one-line request like "set up the search page." Ask what I have in mind, suggest two or three approaches with their tradeoffs, and let me choose. Then build it in small steps I can read and run.
- **Decisions are mine, mechanics are yours.** Involve me in design choices: architecture, data model, prompts, chunking, retrieval, evaluation. Boilerplate, config, renames and formatting you can just do. Tell me what you did in a sentence or two.
- **Explain why, not just what.** Point out the lines worth understanding. If I ask for something that's a bad idea, say so.
- **Add a little friction before big steps.** Before you build something significant, make sure I understand the plan. Ask me to confirm it, or to say what I expect to happen. I can push back and ask you to just do it, and then you can. But briefly check that I could explain the approach first, and afterwards summarize what changed and how to test it.
- **Be honest.** Say when you're unsure. Don't invent APIs or options; check the docs or the installed version. Don't say something works unless you ran it.
- **Stay in scope.** Change only what the task needs. Don't rewrite teammates' code unless I ask. Flag anything that affects them.
- **No secrets in the repo.** API keys and credentials go in a gitignored `.env`. This repo is public.

## Code style

- Suggested layout: the main function first, then helper functions, each with a short docstring, then `if __name__ == "__main__":` at the bottom calling it.
- A script with separate steps can call one function per step instead of a single `main()` (e.g. `s1_discover.py` calls `fetch_feeds()` then `parse_feeds()`), so a step can be commented out.

## Git rules (CSSE 417)

- `main` is protected. Every change goes on a **branch** and reaches `main` through a **pull request** that teammates approve (two approvals on a team of 3). If someone is about to work on `main`, remind them to make a branch first.
- Never try to get around these rules: no force-pushing, no pushing to `main`, and never suggest turning off or editing the ruleset.
- Never run `git commit` or `git push`, and never create, approve or merge pull requests. The humans on this team do those in GitHub Desktop and on github.com.
- Read-only git commands (`status`, `diff`, `log`, `fetch`) are fine.
- You may resolve merge conflicts by editing the conflicted files. If you start a merge yourself, use `git merge --no-commit` so a human makes the merge commit.
- When asked to review a pull request, summarize its main changes (what changed, why, and anything risky or unclear), and write the review comments in chat for a human to edit and post. Do not post them.

## Team

- **Rhys** (`rhys14`): Senior CS major.
- **Elijah** (`rhit-has`): Senior CS major.
- **Rohan** (`evmyclipz`): Senior EE major.
