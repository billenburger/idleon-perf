# idleon-perf

[![Tests](https://github.com/billenburger/idleon-perf/actions/workflows/ci.yml/badge.svg)](https://github.com/billenburger/idleon-perf/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/billenburger/idleon-perf)](https://github.com/billenburger/idleon-perf/releases/latest)

Makes the Steam version of Legends of Idleon run a lot smoother on Windows.

**[Download the latest release](https://github.com/billenburger/idleon-perf/releases/latest)**
(the `idleon-perf-X.Y.Z.zip` file), then follow [Using it](#using-it).

The client is an Electron app running a Stencyl game, and it leaves a lot on the
table: it redraws on every monitor refresh, draws everything through Canvas 2D,
and has a couple of engine bugs that get worse the longer you play. idleon-perf
starts the game with Chromium's debugging port open (localhost only) and patches
the running game in memory. Nothing on disk gets touched. Close the game and
it's back to stock.

Unofficial, not affiliated with or endorsed by Lavaflame2. Use at your own risk.

## What it does

All of these are on by default unless noted. Numbers are from my PC, so yours
will differ depending on your hardware, your monitor and where you are in the
game. Full measurements are in [docs/technical-notes.md](docs/technical-notes.md).

**60 fps cap** (`--fps`). The game redraws as fast as your monitor refreshes, so on
a 240 Hz monitor it draws 240 frames a second for no reason. Game logic runs on
its own fixed 10 ms clock, so capping the draw rate doesn't slow anything down.
Uncapped, Sushi Station sat at 92% main-thread load.

**WebGL renderer** (`--canvas` to skip). The game ships with OpenFL's GPU
renderer compiled out and draws everything through Canvas 2D. This puts it back.
If WebGL won't start on your machine, the game just stays on Canvas 2D and
everything else still applies.

- **Sprite batching** draws a busy map in about 25 draw calls instead of 400+.
  That's about 35% less main-thread time per frame on a busy combat map.
- **GL call cache** drops redundant WebGL calls. It doesn't measurably help
  next to batching, but it's there if you turn batching off.
- **Texture atlas** (`--atlas`, off) is experimental. It gets it down to ~4 draws a
  frame, but I couldn't measure any gain over batching alone.

**Timer fix.** Every time the engine removed an actor it scanned every pending
timer in the game. With a pile of item drops on the ground that was 14% of the
CPU by itself. Indexing timers per actor gave 25-35% more fps on that pile.

**Spelunking tile leak** (`--no-image-sweep` to skip). Spelunking never actually
removes a cave layer's floor tiles, it just makes them invisible. That's around
100,000 hidden tiles an hour if you're going fast, all still processed every
frame and creeping toward the memory cap. idleon-perf cleans up images nothing in
the game can reach anymore. In one session main-thread load went from 63% to 36%.

**Summoning** (`--no-summoning-cache` to skip). Big fights get heavy:
- Every unit's stats come from a giant if-chain, looked up over and over. Caching
  them for one 10 ms game step makes summoning a unit about 17x cheaper, and cuts
  ~15% of main-thread time in busy fights.
- The hit check tests every unit against every enemy. Skipping enemies that
  can't possibly be in range about halves that step with a few hundred units out.

These two give the same results as the game's own code, just faster. Both keep
re-checking a sample of their answers the slow way, and if one ever disagrees
with the game, that patch turns itself off for the rest of the session.

**Alchemy: holding DECANT** (`--no-alchemy-pour` to skip). The longer you hold
DECANT, the faster it pours, with no limit, and after every single unit the game
recounted everything you own. About 15 seconds in that recount was all the game
had time for, and fps fell to 3-4. idleon-perf recounts once per pour step
instead; a 40-second hold stayed above 100 fps. The result is the game's own,
and the patch re-checks itself the same way as the summoning ones.

## Requirements

- Windows, Steam, and the Steam version of Idleon
- [Python 3.10+](https://www.python.org/downloads/). Tick "Add python.exe to PATH"
  when you install it. Nothing else needed.

## Using it

1. Download `idleon-perf-X.Y.Z.zip` from the
   [Releases page](https://github.com/billenburger/idleon-perf/releases/latest) and unzip it
   anywhere (right-click, Extract All).
2. Open Steam, and close Idleon if it's running.
3. Double-click `idleon-perf.bat`. Or from a terminal in this folder:

   ```
   py -m idleon_perf
   ```

   It finds the game through Steam, launches it and patches it.
4. When it says `Ready`, leave the window open while you play. It re-applies
   everything if the page reloads (Ctrl+R) and closes itself when the game does.

To start it from your desktop, right-click `idleon-perf.bat` and pick Send to,
Desktop (create shortcut).

The first time it patches, the page reloads once to switch over to WebGL. If
anything looks off (a missing or dim sprite, a blank menu), close the game and
run it with the stock renderer instead:

```
py -m idleon_perf --canvas
```

Then open an issue with what you saw so I can look at it.

If you'd rather have it as a command (`idleon-perf ...`): `py -m pip install .`

### Options

```
--fps N               draw-rate cap, 0 = the game's default (every refresh). default 60
--canvas              stay on Canvas 2D (no WebGL, batching or GL cache)
--no-batch            draw each sprite separately
--no-gl-cache         don't filter redundant WebGL calls
--atlas               experimental texture atlas
--no-recycle-patch    skip the timer fix
--no-summoning-cache  leave summoning alone
--no-image-sweep      skip the spelunking leak cleanup
--no-alchemy-pour     leave alchemy's DECANT hold alone
--stats N             print fps / load / actor counts every N seconds
--no-auto-reload      log white screens but don't reload for you
--no-crash-watch      no memory log, crash report or auto-reload
--log-dir PATH        where logs go (default .\idleon-perf-logs)
--exe PATH            path to LegendsOfIdleon.exe if Steam can't find it
--port N              debugging port (default 9222, or the next free one)
--chrome-arg FLAG     extra Chromium switch, repeatable
--check               check Python, the game and the port, change nothing
```

When idleon-perf launches the game, your Steam launch options for Idleon don't
apply. Pass anything you need with `--chrome-arg`.

## White screens

Some people get a white screen in the grid minigames (spelunking, sushi,
sneaking) late in the game. That's the game's page process crashing. The window
stays up and Ctrl+R brings it back. Nobody knows the exact cause yet, so while
idleon-perf is running it:

- logs the page's memory every 10 seconds to `idleon-perf-logs\memory-*.csv`
  (keeps the last 20 runs)
- writes `idleon-perf-logs\crashes.log` when the page dies, with what killed it,
  where you were, and the last few minutes of memory, which is enough to tell a
  slow leak from a sudden spike
- reloads the game for you without stealing focus, and re-applies the patches.
  You end up on character select, same as any reload.

From crashing it on purpose every way I could think of, the two likely causes are
running out of JavaScript memory (capped at about 3.5 GB no matter what) or one
of the game's arrays growing past its size limit. The crash report tells you
which. It also warns you when memory gets past 80% of the cap, and calls out any
single actor holding an unusual number of images, since that's what a new leak
would look like.

It catches graphics driver resets under WebGL too (black or frozen screen
instead of white) and reloads for those.

If you hit a white screen, open an issue and attach `crashes.log` and that run's
`memory-*.csv`. The logs folder gets created wherever you started idleon-perf.

## Is it safe?

I've tried to make it as easy to trust as a third-party tool can be.
[SECURITY.md](SECURITY.md) has the full list. The short version:

- **You can read all of it.** Plain Python and JavaScript, no .exe, no
  installer, no admin rights, nothing outside Python's standard library.
- **It never goes online.** Every connection is to 127.0.0.1. The code refuses
  anything else, and a test fails the build if an outside address ever shows up.
- **It only touches Idleon.** Before patching it checks the program on the port
  is actually `LegendsOfIdleon.exe`. If it's a browser or anything else, it stops
  and tells you.
- **Your save, account and game files are never touched.** It's all in memory
  and gone when the game closes.
- **After a game update** it looks for the exact code it patches. If that code
  changed, it won't patch it and says so, instead of guessing.
- **The download is what's in this repo.** Release zips are built by GitHub
  Actions straight from the tagged source and come with a SHA-256 checksum and
  a signed build record. SECURITY.md shows how to check them.

The one real risk: **while the game is running with the debugging port open, any
program on your PC can control the game page.** That stays true until you close
the game, even if you've already closed idleon-perf. The port only listens on
127.0.0.1, so nothing outside your PC can get to it. Don't run it next to
software you don't trust, and just launch normally from Steam when you don't
need it.

## Troubleshooting

Run `idleon-perf.bat --check` first. It says what it found and changes nothing,
and its output is the most useful thing to paste into an issue.

- **"Python isn't installed"**: install it from
  [python.org](https://www.python.org/downloads/) and tick "Add python.exe to
  PATH" on the installer's first screen.
- **Windows warns about running the .bat**: that's because it came from the
  internet. Click Run, or before unzipping, right-click the zip, Properties, tick
  Unblock.
- **"Idleon is running without the debugging port"**: the game was started from
  Steam. Close it and start idleon-perf; it starts the game itself.
- **The game looks wrong** (a missing or dim sprite, a blank menu): close the
  game and run `idleon-perf.bat --canvas`, then open an issue with what you saw.
- The game runs separately from the idleon-perf window, so closing that window
  won't close the game, and the game's own log output doesn't show up there.

## Tests

```
py -m pip install pytest
py -m pytest
```

They cover the pure logic (finding patch points, building the patches, the
WebSocket framing) and don't need the game running.

## License

MIT, see [LICENSE](LICENSE).
