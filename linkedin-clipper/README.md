# LinkedIn Clipper

Turns long business videos (Shark Tank, Dragons' Den, business podcasts, founder interviews) into a
few polished vertical clips for LinkedIn. It is built for **quality over quantity**: Claude scores
every moment with one simple rubric and only the clips that clearly pass are made.

It's free to run: YouTube search and download (yt-dlp), captions and face tracking run on your own
computer, and the judging is done by Claude in your normal Claude chat. No API keys.

## What a clip looks like

- 9:16 vertical, 1080x1920, 30 fps
- Headline at the top, the speaker in a square frame that follows whoever is talking (holds still
  within a shot, switches on camera cuts or a new speaker, like a human editor)
- Big animated captions, 1 to 3 words at a time, the spoken word lights up, numbers and key words in a
  second colour
- Dead air and "um"/"uh" cut out, with a small punch-in zoom on each jump cut
- Audio levelled to the loudness social apps use
- End card with the one-line lesson, your name, and the source credit
- Next to each video: `post.txt`, a ready-to-paste LinkedIn post with the source credited, and a thumbnail

Set `layout = "full"` in `config.toml` for full-screen video with a hook box instead.

## Setup (once)

**Mac:** right-click `setup.command`, choose **Open**, then **Open** again. Answer its questions.
**Windows:** double-click `setup.bat`. If it installs Python or ffmpeg, run it again when it says so.

Then open `config.toml` and fill in your name, handle and colours.

## Running it

Open Claude Code in this repository and say:

> run the LinkedIn clipper

or, with your own videos:

> run the LinkedIn clipper on https://www.youtube.com/watch?v=...

Claude finds videos, reads the transcripts, picks the best moments with the rubric, renders them and
tells you where they are. Finished clips are in `output/<date>/`, best first, with a `README.md` that
ranks them and says why each was picked.

### Without a chat (for scheduled runs later)

`./clip run` (Windows: `clip run`) does the same from a terminal. It starts Claude Code in the
background to do the picking, so you need Claude Code installed and signed in.

Step by step: `./clip find`, then `./clip pick --auto`, then `./clip render`.

## How clips are chosen

See [RUBRIC.md](RUBRIC.md). Four questions, 1 to 5 each: **hook**, **complete**, **value**, **ending**.
A clip is kept only at 16/20 or more with nothing under 4. If nothing passes, no clips are made.

## Copyright

These clips use other people's videos. Every `post.txt` credits the original show and links it, and
the end card names the source. That reduces risk but doesn't remove it: a creator can still ask
LinkedIn to take a clip down. Clips with commentary or a lesson of your own on top are on safer ground.

## Files

| | |
|---|---|
| `bizclip/scout.py` | finds popular long business videos on YouTube |
| `bizclip/fetch.py` | downloads, reads YouTube captions, Whisper for exact word timing |
| `bizclip/pick.py` | the rubric check and the background Claude run |
| `bizclip/timeline.py` | cuts dead air and filler words |
| `bizclip/reframe.py` | face and speaker tracking |
| `bizclip/captions.py` | animated captions and on-screen text |
| `bizclip/card.py` | end card |
| `bizclip/render.py` | puts it all together in one ffmpeg pass |
| `work/` | downloads and transcripts (safe to delete) |
| `state/` | remembers used videos so runs don't repeat |
