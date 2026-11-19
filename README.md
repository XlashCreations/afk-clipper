# AFK Clipper

AFK Clipper watches Twitch streams for you while you're away. When chat explodes or the streamer
screams, it saves the moment as a vertical 9:16 clip with captions, a big hook line at the top, sound
effects and zooms, ready for TikTok, Reels and Shorts. If you have a Claude Pro or Max plan, Claude
can also pick and edit only the best clips for you.

You don't need to know how to code. Setup takes about 10 to 20 minutes the first time.

**Already installed?** Open it like this:

| Mac | Windows |
|---|---|
| Double-click **AFK Clipper** (made by `install.command`) | Double-click the **AFK Clipper** desktop shortcut (made by `install.bat`) |
| or `start.command` to watch it run in a Terminal window | or `start.bat` to watch it run in a window |

**Got this from GitHub?** Run the installer below as usual. To get the newest version later,
double-click `update.command` (Mac) or `update.bat` (Windows). Want to improve it? See
[CONTRIBUTING.md](CONTRIBUTING.md).

---

## What you need

- A Mac (Apple Silicon or Intel) or a Windows 10/11 PC. The Mac version is tested. The Windows version
  hasn't been tested on a real PC yet, so tell the person who sent you this if something breaks.
- About 5 GB of free disk space, plus room for clips (each clip is about 50 to 100 MB with its source video).
- A good internet connection. Each stream being recorded uses about 4 to 8 Mbps.
- Optional: a Claude Pro or Max plan, for the AI editor.

The installer sets up the two programs AFK Clipper needs, **Python** and **ffmpeg**. It asks before
installing anything.

---

## Mac setup

1. **Unzip** `AFK-Clipper.zip` and move the `AFK-Clipper` folder somewhere you'll keep it, like
   your Documents folder.
2. **Run the installer.** Open the folder, **right-click `install.command`**, choose **Open**, then
   **Open** again. (Right-click is needed the first time, because the file didn't come from the App Store.)
   A Terminal window opens and asks a few yes/no questions. Type `y` and press Enter to accept each one.
   - If Python or ffmpeg is missing, it offers to install **Homebrew** first (the standard free
     installer for Mac tools). It asks for your Mac password. Typing it shows nothing on screen. That's normal.
   - The first time, installing takes a few minutes.
3. **Sign in to Claude (optional, for the AI editor).** Near the end, the installer asks
   *"Open Claude Code now to sign in?"*. Type `y`, then type `/login`, finish signing in in the browser,
   and type `/exit`. If you don't have Claude Code yet, install the Claude desktop app from
   claude.ai/download, open it once, then run `install.command` again.
4. **Open AFK Clipper.** Double-click **AFK Clipper** in the folder. Drag it onto your Dock to keep it
   one click away. The review page opens in your browser.

## Windows setup

1. **Unzip** the file (right-click, **Extract All**) and move the `AFK-Clipper` folder somewhere you'll keep it.
2. **Double-click `install.bat`.** If Windows shows "Windows protected your PC", click **More info**,
   then **Run anyway**. Answer `Y` to its questions.
   - If it installs Python or ffmpeg, it asks you to close the window and double-click `install.bat`
     again. That's expected.
3. **Claude (optional, for the AI editor).** Install Claude Code from claude.com/claude-code. Then open
   a terminal (Start menu, type "Terminal"), type `claude`, press Enter, type `/login`, finish in the
   browser, and type `/exit`.
4. **Open AFK Clipper.** Double-click the **AFK Clipper** shortcut the installer put on your desktop.

---

## Using it

Everything happens on the **review page** (http://localhost:8765). It opens when you open AFK Clipper.

1. **Pick who to clip.** Click **Streamers** and add Twitch names (the part after `twitch.tv/`).
2. **Set the topic.** In "Topic being clipped", type the exact Twitch category, for example
   `Grand Theft Auto VI`, and click **Save**. The topic is used for hooks, titles and auto-pick.
3. Click **Start clipping**. Now leave it running. Clips appear on the page as they're made.
4. **Review.** Keep (`K`), reject (`R`), mark as posted (`P`), copy the caption (`C`). You can trim a
   clip, change its hook or pick music before you download it.

**Auto-pick (optional).** To have it find the hottest live streams in your topic by itself, add two free
Twitch keys. The yellow banner on the review page shows how, step by step (dev.twitch.tv/console/apps).
Then tick **Auto-pick**.

**AI editor (optional).** With **AI on** ticked, Claude looks at the candidates every 25 minutes or so,
keeps only the best ones, trims them and writes three hooks, a title and a caption. Its picks
show in the **AI picked** tab. It uses your own Claude plan's usage, not money. When your plan's usage runs
out, the clipper keeps working without it.

**To stop:** click **Stop clipping** on the page to pause. To quit completely, on Mac double-click
`stop.command`, on Windows close the clipper's window or restart the PC.

**Start automatically (Mac, optional):** double-click `autostart-install.command`. AFK Clipper then starts
whenever you log in, restarts if it crashes, and keeps the Mac awake while plugged in.
`autostart-uninstall.command` turns that off.

**Leaving it on overnight:** keep the computer plugged in, with the lid open, and don't let it sleep.

---

## Where your stuff goes

| What | Where |
|---|---|
| Finished clips | `clips/` inside the AFK-Clipper folder, one folder per streamer |
| Your settings | the review page, plus `config.toml` for the fine details |
| Your keys (Twitch, review page password) | `.env`. **Never share this file.** |
| Music | `music/` (5 original tracks included) |
| Log, if something goes wrong | `clips/afkclipper.log` |

**If you share AFK Clipper with someone else**, share the original zip, not your own folder. Your
folder has your keys, your clips and your settings in it.

---

## Music

- The 5 tracks in `music/` are originals, safe for monetized posts. Pick one per clip on the review page.
  Music is off by default.
- The page also suggests a **trending song** for each clip ("Add in app: ..."). Those songs are copyrighted,
  so they're never put into the video. Add them inside TikTok, Reels or Shorts when you post, where the
  app has the licence.
- Don't put chart songs or music ripped from other videos into `music/`. That gets clips muted or blocked.

## Before you post: read this

- **Clips of other streamers are their content.** Reposting them can get copyright claims, strikes or
  takedowns, and your account can lose monetization. Safest: clip streamers who allow clipping, or ask
  them first. In `config.toml`, `only = [...]` limits the clipper to streamers you list, and `never = [...]`
  skips streamers.
- **Music on the stream itself** (the streamer's own background music) can also be claimed. The clipper
  can't remove it.
- **Nudity, gore and similar moments** get clips age-restricted or removed, and can hurt your account.
  Don't post them.
- Each platform has its own rules on reposted content. Adding your own edit and commentary helps.

---

## If something goes wrong

- **"Can't be opened because it is from an unidentified developer" (Mac):** right-click the file,
  choose **Open**, then **Open**.
- **The page doesn't open:** wait a minute and refresh http://localhost:8765. If it still doesn't load,
  look at `clips/afkclipper.log`.
- **No clips yet:** clips only come when a streamer you picked is live and something big happens.
  Small chats rarely spike. Bigger streams clip more often.
- **AI editor says "signed out" or "Claude Code not found":** do the Claude sign-in step again.
- **Start over:** delete the `.venv` folder and run the installer again. Your clips and settings stay.

## Licence notes

The Anton font is under the SIL Open Font License (`fonts/Anton-OFL.txt`). The music and sound effects
were made for AFK Clipper. Other software the installer downloads is listed in `THIRD_PARTY_NOTICES.md`.
