---
name: linkedin-clipper
description: Run the LinkedIn Clipper (linkedin-clipper/ folder) - find business videos, pick only the best moments with the rubric, and render polished vertical clips. Use when asked to run the clipper, make LinkedIn clips, or clip a YouTube link.
---

# Running the LinkedIn Clipper

You are the editor. The app finds and prepares videos and renders clips; **you** choose the moments,
using one rubric. Do the whole run hands-free: the person does not approve clips one by one.

All commands run from the `linkedin-clipper` folder. On Windows use `clip.bat` instead of `./clip`.

## 1. Make sure it's set up

If `linkedin-clipper/.venv` doesn't exist, run `./setup.command` (Mac) or `setup.bat` (Windows) and
wait for it. `./clip check` must show OK for everything except Claude Code.

## 2. Find and read videos

- No links given: `./clip find` (scouts YouTube, downloads 3 videos, makes transcripts).
- Links given: `./clip find --url <link> <link>`.

It prints the run folder, e.g. `work/runs/2026-11-21_1430/`. Downloads take a few minutes.

## 3. Pick the moments (your job)

1. Read `RUBRIC.md` fully.
2. Read `<run>/sources.json`, then read every transcript it lists, all the way through. Lines start
   with the time in seconds.
3. Score candidate moments honestly with the rubric. Keep only clips with 16+/20 and no question
   under 4, at most `per_run` (config, default 5), at most 2 per video. Zero clips is an acceptable
   result. Never lower the bar to fill the quota.
4. Write `<run>/picks.json`:

```json
{"clips": [{
  "video_id": "abc123XYZ00", "start": 1234.5, "end": 1287.0,
  "cut": [[1250.2, 1255.8]],
  "scores": {"hook": 5, "complete": 5, "value": 4, "ending": 5},
  "why": "one sentence on why this will perform",
  "headline": "He turned down $2M for 10% of his company",
  "hook_text": "I said no to $2M",
  "keywords": ["$2", "million", "10%", "bet"],
  "takeaway": "Know your numbers before you walk into the room.",
  "post": "LinkedIn post text...",
  "hashtags": ["entrepreneurship", "startups", "sharktank"]
}]}
```

`start` is the first word of the hook, `end` is right after the last word of the payoff. `cut` is
optional (source-time ranges to remove inside the clip). The renderer snaps to exact words.

## 4. Render

`./clip render`. It re-checks every pick against the rubric bar, then renders each to
`output/<run>/NN-title/` with `clip.mp4`, `post.txt` (caption with the source credit) and
`thumbnail.jpg`, plus `output/<run>/README.md` ranking them.

## 5. Report

Tell the person how many clips were made, the output folder, and for each clip: headline, score,
length and one line on why. If none passed, say so and which video came closest.

## Settings

`config.toml` (copied from `config.example.toml`): brand name, handle and colours, clips per run,
length limits, layout (`framed` or `full`), caption case, and the YouTube searches the scout uses.
