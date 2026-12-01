# Garmin Stats for Claude and Codex

Ask Claude or Codex about your own Garmin data, all of it: sleep, HRV, heart
rate, stress, Body Battery, SpO2, respiration, steps, workouts (with laps, HR zones
and the original FIT files), training status and load, Training Readiness,
VO2max, race predictions, personal records, weight, blood pressure, hydration
and cycle tracking.

I wanted to ask *"am I recovered enough for a hard session?"* and get an answer
based on my own numbers. It's my data and I want all of it, but Garmin's official
Personal API leaves out training status, Training Readiness, blood pressure and
race predictions. So this signs in the same way the Garmin Connect app does,
copies everything to your Mac every hour and lets Claude or Codex query the copy.

It runs on macOS only and works in the Claude desktop app (Cowork), Claude Code
and the Codex CLI, which all use the same skill and the same data.

## Install

You don't need Python or any developer tools. The installer sets up everything it
needs and tells you what it's doing as it goes.

1. Open Terminal (⌘ Space, type *Terminal*, Return).
2. Paste this and press Return:

   ```
   curl -fsSL https://raw.githubusercontent.com/jwiderberg/garminkollen/main/install.sh | bash
   ```

3. Sign in to Garmin in the window that pops up, and enter the code if Garmin
   emails you one.
4. Pick how much history you want, from 30 days to 5 years. You'll see each
   day as it's saved.

If you have Claude Code or Codex, the installer adds the plugin to them and all
you need to do is start a new session. The Claude app needs the plugin uploaded
by hand:

1. The installer opens a Finder window with Garmin-Stats.zip in it. In Claude, go
   to Settings → Plugins, scroll down to Browse plugins, then click Add (top
   right) → Upload plugin. Drag the zip in and click Upload.
2. Claude warns you that *"This plugin includes local MCP servers"*. The server it
   means is the helper you just installed, which reads the data on your Mac, so
   click Continue.

Then ask *"How did I sleep last night?"*

The import takes about half a minute per day of history (roughly 15 minutes for
30 days, 40 for 90) because it fetches everything, and hammering Garmin gets you
blocked. You can close Terminal whenever you like and the rest will carry on in
the background.

If you pick a year or more, the last 30 days are imported first and the hourly
sync then fetches the rest, newest first, 14 days at a time. Five years takes
five or six days with your Mac awake and uses roughly 0.5 GB of disk. [Years of
history](#years-of-history) covers what Garmin still has.

## What you can ask

- *How did I sleep this week compared with last?*
- *Is my HRV trending down?*
- *Summarise my running since September.*
- *What does Garmin say my training status is, and is my load ramping too fast?*
- *Plot my weight and resting heart rate since January.*
- *How does this autumn compare with the last three?*
- *Get five years of my Garmin history.*

## How it works

A background job on your Mac fetches the latest data from Garmin Connect every
hour. It waits at least a second between requests, plus a bit of random delay, and
if Garmin still tells it to slow down it stops and tries again later.

Everything except the FIT files goes into one SQLite file in
`~/.garmin-stats-skills/`. Claude and Codex query that file, so you get answers
without waiting for Garmin.

The plugin has six tools (status, SQL query, raw payload, sync now, keep more
history, sign in) and none of them can change anything in Garmin. It also has a
skill that explains the data to Claude or Codex, including the bits that are easy
to get wrong, e.g. that a missing day doesn't count as zero and that last night's
sleep is filed under today.

## Years of history

Ask Claude or Codex to *"get five years of my Garmin history"*, or run:

```
~/.local/bin/garmin-stats history 5y    # or 90d, 2y...
~/.local/bin/garmin-stats history       # how far it's got
```

If your Mac goes to sleep or loses its connection, the next sync picks up where
the last one stopped. Keeping less history deletes the older days from your Mac,
so the plugin's tools can't do it and the command only will if you add
`--delete-older`.

Garmin doesn't keep everything for ever. On my account, daily totals, sleep, HRV
and workouts go back years (as far as the watch recorded them), but
minute-by-minute heart rate and stress were missing on most of the days I
checked that were over three months old. Anything you've already saved stays on
your Mac for as long as you keep that day, so it's worth starting early.

You can ask about all five years without loading them into the chat. Claude or
Codex writes a query, SQLite does the sums on your Mac and the chat gets the
result, e.g. 60 monthly averages from 1,826 days. There's a limit on how much
a query can return, and the reply says if the result was cut short.

## Your data

- Your password goes to Garmin when you sign in and is never stored. Your Mac
  keeps the sign-in token Garmin sends back, in a file only your user account can
  read.
- The database stays on your Mac and nothing is ever written back to Garmin. When
  you ask a question, the question and the query results go to Anthropic
  (Claude) or OpenAI (Codex), like anything else in the chat.
- When the hourly sync is switched on, macOS tells you that *"garmin-stats can run
  in the background"*. You can turn it off under System Settings → General →
  Login Items & Extensions.
- If Garmin signs you out you'll get a notification. Ask Claude or Codex to
  *"reconnect my Garmin"* and the sign-in window opens again.

This uses the same unofficial sign-in as the Garmin Connect app, via
[python-garminconnect](https://github.com/cyberjunky/python-garminconnect), and
Garmin can change it whenever they like. Only use it with your own account.

## Settings

`~/.garmin-stats-skills/config.toml` (in Finder: ⌘⇧G, paste the path):

| Setting | Default | |
|---|---|---|
| `history_days` | your choice at install | how much history to keep, up to 1826 (5 years). **Lowering it deletes older days from your Mac** |
| `backfill_per_run` | `14` | older days fetched per sync. A higher number is faster but more likely to get you blocked |
| `refresh_days` | `3` | recent days fetched again on every sync, because Garmin revises them |
| `detail` | `full` | `full` = everything Garmin keeps; `core` = sleep, HRV, daily totals, training (about 3× faster) |
| `download_fit` | `true` | save each workout's original recording in `activities/` |
| `request_delay_seconds` | `1.0` | minimum gap between Garmin requests (don't go lower) |
| `sync_interval_minutes` | `60` | how often to sync (then run `garmin-stats schedule`) |
| `store_raw` | `true` | keep Garmin's full detail: minute-level sleep, HR samples, splits |
| `db_path` | `~/.garmin-stats-skills/garmin.db` | where the database is saved |

## Update or uninstall

To update, run the install line again, which also updates the plugin in Claude
Code and Codex, and then start a new session. For the Claude app you need to
upload the new zip. If you'd rather have its plugin updates arrive on their own,
go to Settings → Plugins → Browse plugins → Add → Add marketplace instead and
paste `https://github.com/jwiderberg/garminkollen`.

To uninstall, run this, and remove the plugin from the Claude app as well if you
added it there:

```
curl -fsSL https://raw.githubusercontent.com/jwiderberg/garminkollen/main/uninstall.sh | bash
```

## Under the hood

There's a local stdio MCP server (`garmin-stats mcp`), a launchd agent that runs
`garmin-stats sync` and a skill in `skills/garmin-stats`. Claude's manifest is
in `.claude-plugin` and Codex's is in `.codex-plugin`, but they share the skill
and `.mcp.json`. If you want to add it to Codex by hand, install the helper first
and then run:

```
codex plugin marketplace add jwiderberg/garminkollen
codex plugin add garmin-stats-skills@garmin-stats-skills
```

You can also use it from the command line:

```
garmin-stats status | history [5y] | sync [--days N] | login | schedule [--off] | plugin-zip | logout
```

```bash
uv sync --extra dev && uv run pytest    # tests
./install.sh --no-setup                 # install this checkout
```

Each release has `Garmin-Stats.zip` attached.

## Licence and credits

MIT. See [LICENSE](LICENSE). Not affiliated with or endorsed by Garmin.

This is built on other people's work:

- [python-garminconnect](https://github.com/cyberjunky/python-garminconnect)
  by Ron Klinkien and contributors (MIT), which does the hard work of talking to
  Garmin Connect
- [curl_cffi](https://github.com/lexiforest/curl_cffi) (MIT), which
  garminconnect uses to sign in
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (MIT),
  which the server is built with
- [uv](https://github.com/astral-sh/uv) by Astral (MIT/Apache-2.0), which
  installs the helper and its Python

The full dependency list, with licences, is in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
