# Changelog

## 0.13.0 (2026-12-07)

- **Alchemy: holding DECANT no longer drags the game down.** The longer you hold DECANT, the
  faster the game pours, and after every single unit it recounted everything you own. About 15
  seconds in, that recount was all the game had time for, and it dropped to a few fps.
  idleon-perf now does the recount once per pour step instead of once per unit. In testing, a
  40-second hold stayed above 100 fps where it used to fall to 3-4 fps, and it poured faster.
  Your liquids, levels and item counts come out exactly as the game leaves them. The patch checks
  itself and switches off if they ever wouldn't. `--no-alchemy-pour` leaves it out.
- Fixed a slowdown in the item-drop timer fix: anything holding hundreds of timers rescanned all
  of them each time it got a new one.

## 0.12.0 (2026-12-02)

- **Only ever talks to this PC.** The connection code now refuses any address that isn't
  127.0.0.1, and a test fails the build if an address outside this PC shows up in the code.
- **Picks a free port.** If another program already has port 9222, the game starts on the next
  free port instead of idleon-perf giving up. It still only connects to a port the game itself
  is listening on, and checks again after launching.
- **`--check`**: shows your Python version, where the game is, whether it's running and whether
  it's patched, without changing anything. Paste its output into an issue if something's wrong.
- Fixed finding the game's port on Windows set to a language other than English.
- Plainer messages: says when it's ready, what the debugging port means and when it closes, and
  explains itself if something unexpected goes wrong instead of dumping a bare error.
- Paths shown in the window hide your Windows user name.
- `idleon-perf.bat` tells you how to get Python if it can't find it, and the window title says
  what it is.
- Releases are now built by GitHub Actions from the tagged source, with a SHA-256 checksum and a
  signed build provenance attestation. Tests run on every change.

## 0.11.0 (2026-12-01)

- The game starts on its own: its log output no longer fills the idleon-perf window, and closing
  that window or pressing Ctrl+C no longer closes the game.
- idleon-perf only connects if the debugging port belongs to `LegendsOfIdleon.exe`. A browser or
  other program on that port is refused.
- No extra V8 flags by default.
- Summoning: unit stat lookups are cached for one game step, so summoning a unit is about 17x
  cheaper. Both summoning patches re-check themselves against the game and switch off at the
  first disagreement.

## 0.9.0 (2026-11-27)

- A graphics driver reset under WebGL used to leave a black or frozen game. It's now logged and
  the game reloads onto WebGL.
- The memory log records which actor holds the most images, and idleon-perf warns when one
  passes 3,000, which is what a new leak would look like.
- The spelunking cleanup skips its scan while nothing has changed.

## 0.8.0 (2026-11-27)

- Fixed the spelunking floor-tile leak: finished cave layers' tiles were hidden but never
  removed, about 100,000 an hour of fast play. Main-thread load in spelunking went from 63% to
  36% in testing.
- Crash reports say whether a crash looks like running out of JavaScript memory or an array
  growing past its size limit, and idleon-perf warns at 80% of the memory cap.
- Reloading after a white screen works when the game isn't the active window.

## 0.7.0 (2026-11-27)

- Crash watch: logs memory every 10 seconds, writes `crashes.log` when the game page dies and
  reloads the game for you.

## 0.6.0 (2026-11-27)

- Draws with WebGL by default, with sprite batching and a GL call cache. `--canvas` keeps the
  game's own Canvas 2D renderer. If WebGL can't start, the game stays on Canvas 2D.

## 0.5.0 (2026-11-27)

- First release: 60 fps draw cap and the timer fix for piles of item drops.
