# idleon-perf

Performance patches for the **Legends of Idleon Steam client** on Windows.

The client is an Electron app running a Stencyl/OpenFL game. `idleon-perf`
starts it with Chromium's debugging port open on 127.0.0.1. It then patches
the running game in memory: a frame-rate cap, an engine fix and optional
faster drawing. **Nothing on disk is changed.** Close the game and every patch
is gone.

Unofficial; not affiliated with or endorsed by Lavaflame2. Use at your own risk.

## What it changes

| Patch | Default | Effect (measured on one PC) |
|---|---|---|
| **Frame-rate cap** (`--fps`, default 60) | on | The game redraws on every monitor refresh: 240 times a second on a 240 Hz monitor. Game logic runs in fixed 10 ms steps, so capping drawing doesn't change game speed. Uncapped, Sushi Station drew 226 fps with the main thread 92% busy. |
| **Timer fix** (`Engine.recycleActor`) | on | Removing an actor scanned *every* pending timer. With a big pile of item drops that was 14% of the CPU; indexing timers per actor gave +25-35% fps on that pile. |
| **Summoning: stat lookup cache** | on | The battle looks up every unit's speed in a 52 KB if-chain, 100 times a second. Caching it per logic step: ~15% less main-thread time in busy fights. |
| **Summoning: hit-check fast path** | on | Every few steps, each unit is checked against every enemy. Skipping enemies that are provably out of reach about halves the summoning draw step at 100-380 units. |
| **Spelunking tile leak fix** (`--no-image-sweep` skips it) | on | Spelunking never removes a cave layer's floor tiles, it only makes them invisible: ~100,000 hidden tiles an hour of fast spelunking, all still walked every frame, and growing toward the memory cap. The launcher removes images no game code can reach any more. In a spelunking session: main-thread load 63% -> 36%. |
| **WebGL renderer** | on (`--canvas` turns it off) | The game draws with Canvas 2D. This turns on OpenFL's GPU renderer, which the build compiled out: ~17% cheaper than Canvas before batching. If WebGL can't start on your PC, the game stays on Canvas 2D and the other patches still apply. |
| ↳ sprite batching | with WebGL | Draws a busy map in ~25 draw calls instead of 400+: **-35% main-thread time per frame** on a busy combat map (5.75 vs 8.81 ms). |
| ↳ GL call cache | with WebGL | Drops redundant WebGL state calls. No measurable effect alongside batching; it helps if batching is off. |
| ↳ texture atlas (`--atlas`) | off, experimental | ~4 draws a frame, but no measured gain over batching. |

The summoning patches pick the same results as the game's own code; they only
get there faster. Each one recomputes a sample of its answers the original way
and counts any difference: over 40,000 such checks, there were none.

Your gains depend on your PC, your monitor and where you are in the game. The
full measurements are in [docs/technical-notes.md](docs/technical-notes.md).

## Requirements

- Windows, with Steam and the Steam version of Legends of Idleon
- [Python 3.10 or newer](https://www.python.org/downloads/) (tick "Add
  python.exe to PATH" in the installer). Nothing else to install.

## Use it

1. Start Steam. **Close Idleon** if it's running.
2. Double-click `idleon-perf.bat`, or in a terminal in this folder:

   ```
   py -m idleon_perf
   ```

   It finds the game through Steam, starts it and applies the patches.
3. Leave the window open while you play. It re-applies the patches if the
   page reloads (Ctrl+R) and exits when the game closes.

The first time it patches the game it reloads the page once, to switch drawing
to WebGL. If something looks wrong (a missing or dim sprite, a blank menu),
close the game and start it with the game's own renderer:

```
py -m idleon_perf --canvas
```

(or `idleon-perf.bat --canvas`), and please open an issue describing what you saw.

To install it as a command instead (`idleon-perf ...`): `py -m pip install .`

### Options

```
--fps N               draw-rate cap; 0 = the game's default (every monitor refresh). Default 60
--canvas              keep the game's Canvas 2D renderer (no WebGL, batching or GL call cache)
--no-batch            draw each sprite separately (OpenFL's own WebGL path)
--no-gl-cache         don't filter redundant WebGL calls
--atlas               EXPERIMENTAL texture atlas (no measured gain over batching)
--no-recycle-patch    skip the timer fix
--no-summoning-cache  leave the summoning battle unpatched
--stats N             print fps / main-thread load / actor counts every N seconds
--no-image-sweep      keep the images the game lost (the spelunking tile leak)
--no-auto-reload      log white-screen crashes but don't reload the game yourself
--no-crash-watch      no memory log, crash report or reload
--log-dir PATH        where the logs go (default .\idleon-perf-logs)
--exe PATH            path to LegendsOfIdleon.exe if it isn't found through Steam
--port N              debugging port (default 9222)
--js-flags FLAGS      V8 flags for the launch (default none), e.g.
                      --max-old-space-size=4096 (a heap *limit*, not an allocation)
--chrome-arg FLAG     extra Chromium switch, repeatable
```

When `idleon-perf` starts the game, your Steam launch options for Idleon are
not used. Pass them with `--js-flags` / `--chrome-arg` instead.

## White screens (crash watch)

Some players get a white game screen in grid minigames (spelunking, sushi,
sneaking) deep into the game. That is the game's page process crashing; the
window stays open and Ctrl+R brings the game back. The cause isn't known yet,
so while `idleon-perf` runs it:

- logs the page's memory every 10 s to `idleon-perf-logs\memory-*.csv` (process
  memory, JS heap, live canvases, actors, the current scene and menu; the 20
  newest runs are kept);
- when the page crashes, writes `idleon-perf-logs\crashes.log`: why it ended
  (out of memory or a real crash, from the process exit code), where you were,
  and the last few minutes of memory, which tell a slow leak from a sudden spike;
- reloads the game by pressing Ctrl+R in its window for you (without taking
  focus or touching your keyboard), then re-applies the patches. You land on
  character select, as with any reload.

We crashed the page on purpose every way we could think of. Two causes look
likely for a real white screen: running out of JavaScript memory, which is
capped at about **3.5 GB** whatever `--max-old-space-size` says, or an array
in the game's code growing past its size limit. The crash report says which
it was. The launcher also warns when JavaScript memory passes 80% of the cap.

It also watches for the graphics driver resetting under WebGL (a black or
frozen game rather than a white one) and reloads then too. When one actor
in the game holds an unusual number of images, the launcher says so: that
is how a new leak like spelunking's would show up.

If you get a white screen, please open an issue and attach `crashes.log` and
the `memory-*.csv` from that run. The folder is created where you start
`idleon-perf`. `--no-auto-reload` keeps the logs but leaves the reload to you;
`--no-crash-watch` turns all of it off.

## Safety

- **While the game runs, any program on your PC can control the game page**
  through the debugging port. That lasts until you close the game, even if
  you close `idleon-perf` first. The port only listens on 127.0.0.1, so other
  machines can't reach it. Don't run it alongside software you don't trust,
  and start the game normally from Steam when you don't need the patches.
- **It only ever connects to Idleon.** Before patching, it checks that the
  program on the debugging port is `LegendsOfIdleon.exe`. If a browser or
  another app is using that port, it stops and says so.
- Game files are never modified. Everything is applied in memory over the
  debugging connection and disappears when the game closes.
- After a game update, `idleon-perf` looks for the exact code it patches. If
  that code changed, it refuses to patch and says so, instead of guessing.
- **The summoning patches check themselves.** They regularly recompute a
  value the game's own way and compare. One mismatch turns that patch off for
  the rest of the session, so the game goes back to its own code.
- The game runs detached from the `idleon-perf` window. Its log output isn't
  shown, and closing or pressing Ctrl+C in that window doesn't close the game.
- This is a third-party tool. Using it is your own decision, and your own risk.

## Tests

```
py -m pip install pytest
py -m pytest
```

The tests cover the pure logic (finding the patch points, building the patch
expression, the WebSocket framing); they don't need the game.

## License

MIT; see [LICENSE](LICENSE).
