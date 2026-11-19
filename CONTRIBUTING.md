# Working on AFK Clipper together

This is a private repo shared between friends. Everyone runs their own copy, and anyone can improve the
shared code. You don't need to code yourself: your Claude (Pro or Max plan) can do every step below.
You can paste this whole file to Claude and say "help me make this change".

## Get it the first time

```bash
git clone https://github.com/XlashCreations/afk-clipper.git AFK-Clipper
cd AFK-Clipper
```

Then run the installer as the README says (`install.command` on Mac, `install.bat` on Windows).
The installer makes your own `config.toml` from `config.example.toml`.

## Get the newest version

Double-click **`update.command`** (Mac) or **`update.bat`** (Windows), or run `git pull`.
Your settings, keys and clips stay as they are. A running clipper picks up the new code after it restarts.

## What never goes in the repo

These stay on your computer only, and `.gitignore` already blocks them:

- `.env` (Twitch keys, review page password)
- `config.toml` (your streamers, topic and settings). If you add a **new** setting, add it with a safe
  default to `config.example.toml` too, so everyone gets it.
- clips, recordings, `buffer/`, logs, `.venv/`
- photos of yourself, your streamer lists, anything with your name or email

Before you push, check with `git status` that none of these show up.

## Make a change (the short version)

1. Start from the newest code: `git checkout main && git pull`
2. Make a branch named after the change: `git checkout -b fix-caption-timing`
3. Make **one** focused change. Small pull requests get reviewed and merged fast; big mixed ones stall.
4. Run the tests and make sure they pass:
   ```bash
   .venv/bin/python -m pytest -q        # Windows: .venv\Scripts\python -m pytest -q
   ```
   If you changed how something works, add or update a test in `tests/`.
5. Commit and push your branch:
   ```bash
   git add -A && git commit -m "Fix caption timing on short clips"
   git push -u origin fix-caption-timing
   ```
6. Open a pull request on GitHub (or `gh pr create --fill`). Say in a few lines **what** changed,
   **why**, and how you checked it (for example "clipped 3 streams, captions now line up").
7. Someone else looks at it and merges it. Don't merge your own big changes without a second look.

## Asking Claude to do it

Something like this works well:

> Read CONTRIBUTING.md. Then make this change on a new branch: <what you want>. Keep it small, run the
> tests, and open a pull request. Don't commit config.toml, .env, clips or anything personal.

## Ground rules

- Keep `main` working: never push straight to `main`.
- One idea per pull request.
- Don't add paid APIs or new big downloads without asking the group first.
- Music and sound effects must be original or properly licensed (see THIRD_PARTY_NOTICES.md).
