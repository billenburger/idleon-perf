# Idleon client performance

Measured 2026-11-27 on one desktop PC (6-core CPU, high-end GPU, 240 Hz monitor) with the Chrome DevTools Protocol against the live
Steam client. Tool: `idleon-perf` (`idleon_perf/launcher.py`).

## What the client is

- Electron 11.5 / Chromium 87 wrapper (`resources/app.asar`). Its
  `src/main/config.js` sets `OVERLAY_FIX`, which forces `--in-process-gpu
  --disable-direct-composition` (a Steam-overlay workaround).
- The game is a Stencyl project (Haxe -> OpenFL/Lime HTML5), one 25 MB
  `distBuild/static/game/N.js`, running in an iframe on a 960x540 canvas.
- **Renderer: Canvas 2D by default.** The Lime window config has
  `context.type:null`, so Lime never tries WebGL. See "WebGL renderer" below
  for how `idleon-perf` turns OpenFL's GPU renderer back on (the default
  since VERSION 6; `--canvas` keeps Canvas 2D).
- **Game logic is single-threaded JavaScript on a fixed 10 ms step**
  (Stencyl `Engine.postUpdate`: `while (acc > STEP_SIZE) update(10)`, frame
  delta capped at 200 ms). Drawing happens once per frame. So the frame
  rate never changes game speed until a frame takes >200 ms, after which
  game time slows down.

RAM is not a constraint: the renderer used ~2 GB of the 12 GB heap the Steam
launch option allows; garbage collection was <0.5% of CPU in every profile.
The limit is one CPU core.

## Findings

| Scene | fps | main thread | notes |
|---|---|---|---|
| Sushi Station (light) | 226 | 92% | redrawing every 240 Hz refresh |
| Combat map, normal | 40-48 | 99% | ~1,850-2,400 canvas draw calls/frame |
| Combat, full inventory, ~5 min | 72 -> 3 | 99.7% | ground drops pile up |

Combat CPU split: ~40% Stencyl logic (per-actor updates, behaviours),
~30% canvas drawing (`drawImage`/`setTransform` + OpenFL display-list
transforms), ~18% browser overhead, ~4% `getImageData` from software
glow/outline filters.

### GPU vs software canvas (A/B 2026-11-27)

Same busy map, uncapped, three 8 s CPU profiles per side; "drawing" is time
under OpenFL's `__render`, per rendered frame.

| | actors | fps | drawing ms/frame | browser native share |
|---|---|---|---|---|
| GPU canvas (default) | 308-359 | 139-151 | 1.8-2.1 | 28-30% |
| `--disable-accelerated-2d-canvas` | 260-316 | 102-112 | 2.1-2.3 | 37-43% |

Software canvas is ~25% slower even with fewer actors: removing the
`getImageData` GPU readbacks doesn't pay for rasterising every sprite on the
main thread. Keep the default. (`idleon-perf --chrome-arg=...` runs such
A/Bs.)

### WebGL renderer (`--webgl`, 2026-11-27)

**Default since VERSION 6** (`--canvas` opts out; `--webgl` is still
accepted). If WebGL can't start, Lime falls back to a Canvas 2D context by
itself, and the restored `__createRenderer` hands any non-GL context type to
the original method. The launcher reloads into WebGL once. If the patched page
still reports `renderer=canvas` after that reload, it says so and stops
(`webgl_step`); before this it would have reloaded every few seconds forever.
A Ctrl+R after WebGL worked gets the WebGL reload again.

Forcing `type:"webgl"` alone gives a black screen: the game is built with
OpenFL's `canvas` define, which compiles the OPENGL/WEBGL case out of
`Stage.__createRenderer`, so no renderer exists and Stencyl's
`GLUtil.initialize` throws on the null `stage.context3D`. But
`OpenGLRenderer`, `Context3D` and every `Context3D*` draw class are still in
the bundle. `idleon_perf/webgl.js` restores that case verbatim from OpenFL 9 at the
Lime window constructor (before the stage exists) and asks Lime for WebGL.
Character select and a busy combat map render the same as Canvas 2D.

Same busy map, uncapped:

| | actors | fps | main thread | JS drawing ms/frame | browser native | idle |
|---|---|---|---|---|---|---|
| Canvas 2D | 308-359 | 139-151 | 96-97% | 1.8-2.1 | 28-30% | ~3% |
| WebGL | 299-335 | 144-168 | 91-92% | 2.7-2.9 | 4.5-5% | ~9% |

Non-logic cost per frame: ~4.1 ms WebGL vs ~5.0 ms canvas (-17%). OpenFL's
GL renderer doesn't batch: one draw call per sprite (~365/frame), and
`updateShader` -> `Shader.__updateGL` -> `ShaderParameter.__updateGL` is 37%
of drawing time, re-sending every shader parameter per sprite.

**GL state cache** (`idleon_perf/glcache.js`, on with `--webgl`): of the GL calls
that setup makes, `enable/disableVertexAttribArray`, `vertexAttrib4f`,
`activeTexture` and `uniform1i` were 100% no-ops and `bindTexture` 51%
(~760k/s). The cache skips calls that wouldn't change state (93% of the calls
it wraps) and drops its caches whenever the state could change behind it
(VAO switch, deletes, relink, context loss). A/B alternating on/off in a
2,200-2,900-actor scene: ~10-15% less main-thread time per frame.

**Sprite batching** (`idleon_perf/batch.js`, on with `--webgl`; `--no-batch` turns it
off). In Idleon nearly every sprite has its own texture (333 textures for 353
sprites in one frame), so batching by shared texture would save nothing. Instead
the batcher binds up to 16 textures per draw call and the fragment shader picks
one per quad. `Context3DBitmap.render` queues plain sprites (default shader, no
mask or scrollRect) with their transform applied on the CPU. Every Context3D
entry point that changes state, draws, clears or presents flushes the queue
first, so draw order and masks are preserved. The flush keeps Context3D's
mirror of GL state accurate, so OpenFL's own draws are unaffected.

- Screenshots with batching on and off are pixel-identical in static areas
  (UI bar, panels, text); the only differences are animated things.
- Busy combat map, 60 fps cap, alternating on/off in 2 s windows (6 pairs):
  **6.7 vs 9.7 ms main-thread time per frame (-31%)**, ~25 draw calls per frame
  instead of 400-650. Drawing fell from 32% to 18% of CPU samples.
- What remains in drawing time is mostly `bindTexture` (16 per draw).

**Texture atlas** (`--atlas`, off by default). Copies small textures (≤256 px)
into shared 2048×2048 pages, GPU to GPU via `copyTexSubImage2D` through a
read framebuffer. Each copy gets a 1-texel border that duplicates its edges,
so smoothed sprites don't bleed into their neighbours. Things that matter:

- Stencyl gives every actor its own BitmapData over a shared lime Image (396
  textures for 10 images in one scene), and keeps making new ones (~185/s on
  the combat map). Copies are keyed by image and version, so a new actor reuses
  the existing copy. Without this, the atlas copied constantly and was slower
  than batching alone.
- A texture is copied only after it has been drawn unchanged in 3 frames.
  Uploads bump a stamp that triggers a recopy. Render targets, alpha-only
  textures and textures that keep changing are never atlased. When the pages
  fill up, the atlas is rebuilt (it turns itself off after more than 3
  rebuilds in 10 s).
- `checkFramebufferStatus` can stall on the GPU. It's only queried for
  textures that weren't uploaded from an RGBA image.

Result on the busy map: 96% of sprites drawn from the atlas, **4-5 draw calls
per frame**. But main-thread time matches batching alone within noise (median
10.6 vs 10.8 ms; OpenFL 15.4). Some atlas windows ran at ~54 fps with the CPU
only ~57% busy, which hints at GPU-side cost. `bindTexture` was mostly filtered
by the GL cache already, so its native cost was smaller than its profile share
suggested. Kept as opt-in until a heavier scene shows a gain.

**Sharing one texture per image** (tried, dropped): halved draws again but no
main-thread change. It also showed that **the game draws into canvas-backed
lime Images without bumping `image.version`**. Anything that caches GPU copies
by image (the atlas included) must only trust `<img>`-backed images or watch
for re-uploads. The atlas recopies on every upload and only shares copies
between textures that were each uploaded from the same image version, so it
isn't exposed the same way.

**Where it stands:** with batching on, drawing is no longer the bottleneck.
On the busy map the main thread is mostly Stencyl logic (actor updates,
timers). Fewer draw calls past this point don't show up in frame time.
- The flush-first wrappers run thousands of times a frame. A first version
  used `f.apply(this, arguments)` and was itself 65% of drawing time. Keep
  them to fixed parameters and to entry points only.


### Summoning (profiled 2026-11-27)

Busy fight (~800 sprites/frame) with WebGL + batching: 57-58 fps, main thread
64-83% busy, occasional 250 ms hitches. Drawing is ~12% of the main thread.
Most of it is game logic in two scripts:

| | main-thread share |
|---|---|
| `ActorEvents_623` (summoning screen), inclusive | 17-35%, grows with the fight |
| of which `_event_13` (its draw handler), self | ~13% |
| `ActorEvents_579._customBlock_Summoning` (stat lookup) | 10-16% |

`_customBlock_Summoning` is one 52 KB chain of `if ("Key" == e) return ...`.
Every 10 ms step, `_event_11` looks up `"UnitSpd"` for every unit and
`"EnemySpd"` for every enemy:

- UnitSpd sits ~70% of the way down the chain.
- EnemySpd falls through all of it into `_customBlock_Summoning2`.
- Both call `"EndlessModifierID"` twice, and that recurses once.

So each lookup is about five chain walks.

**Lookup cache** (`idleon_perf/summoning.js`, on by default; `--no-summoning-cache`
turns it off). Caches those three keys per argument for one `Engine.update`
step. They are pure reads of the unit table, the wave's endless modifier and
opponent difficulty. Every 64th hit is recomputed and compared.

- In a busy fight: 4,778 checks, 0 mismatches.
- Up to 36,000 lookups/s served from the cache.
- About 5-8% less main-thread time per frame. Load rose through the A/B, so
  each off window was compared with the on windows either side of it.

**Summoning units (profiled 2026-12-01, a late fight with 400-800 units).**
The main thread ran 92-99% busy at 26-60 fps. `_customEvent_SummonUnitq`
(one call per charge, from the hold timer in `_event_11` or a mouse release
in `_event_12`) was 8-16% of it. Nearly all of that was `_customBlock_Summoning`:
- every spawned unit looks up UnitHP, UnitDMG and UnitSpd;
- UnitHP and UnitDMG are about 15 `SummUpgBonus` lookups each;
- a doubled upgrade's lookup also runs `getbonus2(597)`, `SummUpgBonus(78)`
  and the stone trials.

The cache now covers `SummUpgBonus` too. Its inputs (upgrade levels, the
Doubler list, talent 597, stone trials) don't change mid-fight. UnitHP and
UnitDMG read live battle state (`GenINFO[123/124/185]`), so they stay
uncached. Microbenchmark in the live game (HP + DMG + Spd for each of the 7
unit types, 2,100 units per round, 3 rounds): **148-153 µs per spawned unit
uncached, 8.5-9.0 µs cached**, about 17× cheaper, with identical sums.
Not yet re-measured in a real fight.

Also from that profile: `drawString` was ~12%. The engine caches drawn text
per (string, font, alpha), so this is text that changes every frame.
Each miss builds a new bitmap and uploads a texture. Not patched yet.

Timing facts from the same fight:
- **Logic steps stay at ~100/s**, even at 99% main thread.
- **Mouse releases are per frame, not per step.** `onMouseUp` only sets a
  boolean. `Engine.update` fires `whenMouseReleased` from it, and
  `fa.update()` clears it after every step. So all taps that land in one
  frame make one summon (rapid clicking can't beat the frame rate).
- **The hit check is limited by frame rate.** `_event_11` counts
  `GenINFO[122]` down per step. The draw handler runs the hit pass at `<= 0`
  and resets it to 3, so passes run at min(33/s, fps).

**The battle runs in the draw handler.** `_event_13` doesn't just draw. It
also runs the battle:
- moves unit and enemy sprites;
- runs the hit check;
- ages damage numbers and splats;
- removes the dead.

So the battle's pace follows the draw rate. A timing probe (an instrumented
copy of the handler with timers between sections) put almost all of it in
the **hit check**. Every third logic step, each ready unit is walked against
every enemy in list order. The first enemy that is alive and within
`DistanceEqn` reach gets hit. Every value goes through `Script.asNumber`, so
the cost is units × enemies.

**Hit-check fast path** (`idleon_perf/summoning_draw.js`, on with the cache):
- When a pass starts, enemy x, y and reach are converted to numbers once.
- An enemy is skipped when `DistanceEqn`'s first term alone already reaches
  it. That term is `.9604339*max(|dx|,|dy|)`, a lower bound on the distance.
- The rest get the game's own test (live HP, the game's `DistanceEqn`) in the
  same order, so the same enemy is chosen. The game's code then plays the hit.
- Every 64th unit is also scanned the original way: 15,000+ checks over two
  fights, 0 mismatches.
- With every patch compiled properly (next section), the whole draw handler
  costs 1.3-1.9 ms/frame at 100-345 units with the fast path off, and
  0.8-1.0 ms on. In that fight the launcher read 60 fps at 40-51% main thread;
  the morning's fight read 57-58 fps at 64-83%. Those are different fights, so
  this isn't an A/B.

The probe's first readings (47 ms/frame, 16 fps at 348 units) were wrong. The
probe was compiled at the breakpoint, which made it about 1,000× slower (next
section). The 13% "self" in the profile above was measured while every
launcher patch was slowed the same way.

### Patches must not be compiled at the breakpoint (found 2026-11-27)

The launcher evaluates its patches in a paused `Engine.onUpdate` frame. That
is the only place `this` is the engine and the game's minified names are in
scope. But V8 compiles code evaluated there (`Debugger.evaluateOnCallFrame`)
for debug-evaluate and never optimizes it, even after the debugger detaches.

The same numeric loop:

| compiled by | time |
|---|---|
| `evaluateOnCallFrame` | 204 ms |
| `new Function` / indirect eval at the same breakpoint | 0.19 ms |
| the page itself | 0.19 ms |

Every patch before VERSION 5 ran that way: the batching renderer, the GL
cache, the recycle fix and the summoning cache. Their gains were measured
with that handicap.

Re-measured on VERSION 5, combat stress map, 200-380 actors, main-thread
ms/frame:

| | batching on/off A/B, 6+6 rounds | 3-way, 4 rounds each (median) |
|---|---|---|
| OpenFL renderer | 8.81 | 9.15 |
| sprite batching | 5.75 (-35%) | 6.24 |
| + atlas | | 6.72, one round at 13.3 ms / 43 fps |

Batching gains a little more than the -31% measured before the fix. The atlas
is still no better than batching alone, and still opt-in.

GL cache on/off with batching on (same map, 6+6 rounds): 7.55 vs 7.66 ms/frame
mean, and medians about 7.2 vs 7.4. That's within noise. With batching it
only skips ~6,000 redundant calls/s, out of 50,000-90,000 GL calls/s that pass
through its wrappers. Its 10-15% gain was measured before batching, when there
were 400+ draws a frame. It stays on: it costs nothing measurable and still
helps if batching is turned off.

Summoning lookup cache on/off, busy fight, 3 s windows. Busy stretch, 230-380
units, main-thread ms/frame:

| on | off | difference |
|---|---|---|
| 7.41 | 8.17 | -9% |
| 6.80 | 9.20 | -26% |
| 10.64 | 11.99 | -11% |
| 9.02 | 11.15 | -19% |
| 9.62 | 11.43 | -16% |

About -15%, against 5-8% before the fix. It served 31,000-44,000 lookups/s
from the cache, with 26,889 self-checks and 0 mismatches. That fight held
~60 fps throughout; the busiest windows were 54-72% main thread.

Fix: `compiled_at_global` in `idleon_perf/launcher.py`. The breakpoint only calls each
patch; its source is compiled by an indirect eval. It gets `this`, the class
registry and a resolver for module-scope names as arguments. The hit-check
patch uses the resolver once, to pass the game's minified names into a
`new Function` copy of the handler. Rule for new patches: no function a patch
leaves behind may be created by code evaluated directly at the breakpoint.

### Uncapped redraw on high-refresh monitors

The game sets `frameRate 65`; Lime's `setFrameRate` treats anything >= 60 as
`framePeriod = -1` ("every requestAnimationFrame"). At 240 Hz that is ~4x
the drawing work for nothing. `idleon-perf` sets `framePeriod = 1000/fps`
(default 60). Only helps scenes that were above the cap.

### Full inventory: item drops

While the inventory is full, every drop stays on the ground for its 25-min
despawn timer. Each drop (actor type 44, `ActorEvents_44`) owns ~8 engine
timers: repeating 50/100/500/600/700 ms, a 10-min one, the 25-min despawn,
and a 2 s pickup retry. 4,500 drops = ~40k timers walked every 10 ms step.

Each failed pickup also spawned a "FULL_INVENTORY" popup actor (type 34,
`ActorEvents_34`), queued at (8,457). They peaked at ~4,800 live; recycling
them took 4.6 -> 12.8 fps. **The in-game option that turns these popups off**
(it is `OptionsListAccount[539]`) makes each popup recycle itself in `init`
— they are still created, but don't live.

**The only real fix is not letting the inventory fill.** Nothing client-side
makes thousands of ground drops cheap.

### Engine.recycleActor is O(all timers)

Stencyl's `recycleActor` cancels the actor's timers by scanning every
pending timer and splicing matches out. With ~40k timers this was 14% of CPU
on its own. `idleon_perf/patches.js` indexes timers per actor and marks them
`done` instead (`Engine.update` already skips and drops done timers; removed
timers never ran again in the original either). A/B on the same drop pile:
3.1 -> 3.8 and 2.6 -> 3.5 fps (+25-35%); timer counts identical either way.

The per-actor list drops finished timers when it reaches twice its live
count (at least 64). Until 2026-12-07 it compacted at a fixed 64, which
re-filtered the whole list on every new timer once an actor held 64+ live
ones (some actors hold hundreds): quadratic over the actor's life.

### Alchemy: holding DECANT (profiled 2026-12-07)

Holding DECANT pours a cauldron's liquid into its Rate, Cap, ... upgrades.
The pour tick (`ActorEvents_232._event_liquidboosthold`, every 20 ms of
game time) speeds up for as long as the button is held, with no ceiling:
tick n pours ceil(n/15)+2 units once it is going, so ~30 s in it is
~3,000 units a second. Every unit ends with the "z" branch of
`_customEvent_PostOfficeIMG`, a full recount of everything owned
(inventory, storage chests, liquids, meals, spices, ...) into two maps:
0.41 of the 0.48 ms each unit costs.

30-s holds, logged by reading the game's state (pour rate from the liquid
totals, game time from `Engine.totalElapsedTime`):

| | poured | rate at 25-30 s | main thread at 15 s+ |
|---|---|---|---|
| idleon-perf on (60 cap) | 58,821 | 2,929/s | 98-99% |
| idleon-perf switched off in place (uncapped) | 49,047 | 2,580/s | 97-98% |
| unpatched game (Canvas 2D, uncapped) | 56,319 | 2,541/s | 99-100% |

So the lag is the game's own and the same with or without idleon-perf.
The game clock fell ~3 s behind over a 33-s hold (frames over 200 ms are
cut short), which is why the pour seemed to ramp at different speeds.

`idleon_perf/alchemy_pour.js` skips the "z" recounts inside a pour tick and runs
one when the tick returns. The recount only reads game state, and nothing
in a pour tick reads the maps between units, so the maps (and the
`CountInventory` the recount triggers) end the tick as the game leaves
them. A getter on the two maps runs a pending recount first if anything
does read them mid-tick, and any other `PostOfficeIMG` call mid-tick runs it
first too. Every 64th coalesced recount is run twice and the maps
compared; a difference turns the patch off. The tick is the `TimedTask`
the behaviour registers in init, `runPeriodically(20, w(this,
this._event_liquidboosthold))`, and `w` binds the method once per
instance. So the patch replaces `_event_liquidboosthold` on the prototype,
and every behaviour created later binds the patched handler itself; for
ones that already exist it finds the task by the game's bound function
and swaps in a wrapper.

The first version only did the second part, lazily, on an instance's
first recount. But init recounts (`PostOfficeIMG` "y" and "z") long
before it registers the task, so any instance created after the patch
was marked as seen with no task and never coalesced. Under idleon-perf,
which patches at the title screen, that was every instance: a full
DECANT hold logged 0 patched ticks. It passed the first live test only
because that patch went in mid-session. Caught before release; the test
harness now runs init's recount before registering the timer.

Live, in the unpatched game with only this patch added (uncapped, Canvas
2D), against the unpatched hold above:

| | poured | rate at 25-30 s | fps at 5 / 15 / 25 s |
|---|---|---|---|
| unpatched, 35-s hold | 56,319 | 2,541/s | 92 / 13 / 4 |
| + alchemy_pour.js, 39-s hold | 104,502 | 3,990/s | 178 / 111 / 109 |

124,577 recounts became 1,904; 29 self-checks, 0 mismatches, 0 mid-tick
reads. The pour itself runs faster because the game clock no longer falls
behind.

Re-checked with the fixed version under the full idleon-perf 0.13.0 launcher
(patched at the title screen, page reloaded, then a ~30-s hold): 3,673
pour ticks, 160,345 recounts deferred and 2,196 run, 34 self-checks, 0
mismatches.

The bubble long-press (`BubbleHoldDown`, from the draw handler `_event_4`)
is a separate path: one upgrade press per 4 drawn frames once it is going,
so it follows the draw rate (15/s at the 60 cap). In the unpatched game
with a 60 cap it added ~4% main thread and didn't grow over a 20-s hold.

### White screens: crash watch (added 2026-11-27)

Players hit white screens in the grid minigames (spelunking, sushi, sneaking)
deep into the game: the renderer process dies, Electron's main process lives
on, Ctrl+R recovers. The client has crash reporting off (no dumps) and
Windows logs nothing, so the cause is unknown. `idleon_perf/crashwatch.py`:

- holds a handle to the renderer (PID from the browser target's
  `SystemInfo.getProcessInfo`); `GetExitCodeProcess` after it dies names the
  cause (0xE0000008 = Chromium OOM, 0xC0000005 = access violation, ...);
- every 10 s logs private/working-set MB, JS heap, DOM nodes, live canvases
  and their megapixels (patches.js tracks every `createElement('canvas')`
  through a WeakRef), actors, scene and `MenuType`/`MenuType2`;
- on a crash writes `crashes.log` (exit code, scene, leak-vs-spike summary,
  last 30 samples) and reloads.

Found while testing with `Page.crash` (exit 0x80000003, Chromium's
IMMEDIATE_CRASH): **a crashed page leaves the debugging port** (`/json/list`
and `Target.getTargets` are both empty), so there is nothing to send
`Page.reload` to. The launcher instead posts Ctrl+R to the window: plain
posted WM_KEYDOWNs did nothing (Chromium reads Ctrl from the thread's
keyboard state), so it attaches to the window's input thread and sets Ctrl
down there with `SetKeyboardState` for the half second the keys are handled.
No focus change, no real input. Verified live twice: crash to WebGL back in
~25 s (two reloads: the Ctrl+R, then the WebGL reload), stats resume. A
reload lands on character select. A normal reload (the WebGL one) keeps the
renderer alive, so it isn't counted as a crash. After a reload the
Performance domain can come back off; `GameSession.metrics()` re-enables it.

#### Crash tests (2026-11-27): what kills the page, and the code it leaves

Each test ran in the live game page at character select (script: push one
resource until the renderer dies, polling every second):

| Test | Died at | Exit code |
|---|---|---|
| JS heap: small objects, ~40 MB/tick | +3.8 GB after ~10 s of GC stall (heap cap 3,586 MB) | `0xFFFF7003` |
| Array pushed forever | ~110-130M elements, process only 2.7 GB | `0xFFFF7003` |
| 2048x2048 2D canvases (16 MB each, pixels touched) | 904 canvases, renderer at ~16 GB, 4 fps first | `0x00001B64` |
| `Map` past 2^24 entries | didn't die: a RangeError at exactly 16,777,216 | - |
| `Page.crash` (debugger) | at once | `0x80000003` |

- **The JS heap is capped at ~3.5 GB.** `performance.memory.jsHeapSizeLimit`
  reads 3,586 MB although the renderer's command line has
  `--js-flags=--max-old-space-size=12288` (pointer compression in this V8
  build caps the heap near 4 GB). The common Steam launch option does
  nothing past that, and the heap test filled the cap and died.
- **0xFFFF7003 is crashpad's "not connected to handler"**: crash reporting
  is off, so every V8 fatal error (heap OOM *and* the array size limit)
  exits with the same code. The crash report tells them apart from the
  samples (`diagnose`): heap near the cap, or memory climbing >1 GB/min,
  means OOM; otherwise a runaway array/string.
- Native memory (canvases, images) has a far higher ceiling (~16 GB here)
  and slows the game to a crawl first, so it is the least likely silent cause.
- A Map/Set at its size limit throws instead of crashing: in the game that
  would stop its loop (a frozen game), not white-screen it.
- `performance.memory` in the page is coarse (stuck at 159 MB through the
  heap test); the CSV uses `Performance.getMetrics` instead.

The launcher warns once when the JS heap passes 80% of the cap.

Recovery found two snags while testing: the launcher exited when the page
stalled in GC (a timed-out status call; now it keeps waiting while the
renderer is alive), and posted Ctrl+R does nothing while the game isn't the
active window (Electron only runs the shortcut for an active window), so
`post_ctrl_r` sends WM_ACTIVATE/WM_SETFOCUS first and the inverse after.
The launcher, started on an already white-screened game, now reloads it.

Next: a real crash. Its report says which of the two V8 causes it was;
then heap snapshots (OOM) or a search for the growing array in that
minigame's code (size limit).

### Spelunking leaks its floor tiles (found 2026-11-27)

Found by scanning the live game state for collections that only grow
(walk `gameAttributes` and every actor's behaviour fields, diff two scans a
few minutes apart) while spelunking. Nothing in the game's own lists grew;
the spelunking actor's **attached images** did, by ~1,400 a minute: 7,800
after a few minutes, every one the same 72x61 floor tile, 99% at alpha 0.

Cause, in ActorEvents_713: `_customEvent_InsideCavernStuff` builds each cave
layer's floor into `_UIinventory16[17][0..143]` with `addImgInst("CaveTile..")`
+ `attachImageToActor`. Finishing a layer (`_customEvent_SpelunkStuff`, the
`runLater` fade loop) only `fadeImageTo(.., 0)`s the old tiles; the next layer
overwrites the array slots without `removeImage`. The old tiles stay attached
to the actor, unreachable, for as long as the scene lives. Traced live by
wrapping that actor's `attachedImages.push` for 5 s (stack per attach).

Cost: ~2-3 KB of JS heap each (heap 109 -> 126 MB over ~7k tiles), and the
display list walks them every frame. At fast layer clears that's ~100k
tiles an hour: the game slows down the longer you spelunk, and a long
session heads for the 3.5 GB heap cap. This is a plausible cause of the
spelunking white screens; not yet proven to be *the* cause.

Sushi (ActorEvents_741, menu 102) and sneaking (ActorEvents_623, menu 56)
were scanned the same way the same day: nothing grew in 2.5 min of play
each. They only churn garbage (sneaking's heap saw-tooths 120 -> 375 MB).

Fix (`idleon_perf/imagesweep.js`, on by default, `--no-image-sweep` to skip): every
10 s, for actors with 300+ attached images, remove images that no script can
reach (walk every actor's and the scene's behaviour fields, arrays, plain
objects and haxe maps), are at alpha 0, and have been both for 20 s - exactly
what `Script.removeImage` does, at most 1,500 a pass. Dry run first: all
10,665 candidates were the leaked tiles, nothing visible, and every image a
script still held was kept. Live: 7,500 removed in ~70 s, **main thread
63% -> 36%** at 60 fps in spelunking. A pass costs ~20-27 ms (the reference
walk), once every 10 s.

### Garbage churn is the autosave, not the minigames (2026-11-27)

Sushi and sneaking heaps saw-tooth by 100-170 MB a minute. A sampling heap
profile (Chromium 87 ignores `includeObjectsCollectedBy*GC`, so it shows
what survived the minor GCs: sample from one major GC to the next) puts
99.5% of the deep-copy allocations under `_event_SAVING` -> `saveGame` ->
`saveToSharedObject` -> `D.clone`: every local save deep-clones the whole
game state with the `cloner` library, then drops the copy. A 30 s CPU
profile: one save, ~100 ms of main thread (a ~6-frame hitch), 0.2% overall.
**Not patched on purpose**: a faster clone that differs in one edge case
would corrupt saves. The developer's fix would be to serialize the live
state directly instead of cloning it first.

### WebGL context loss, leak alarm, one-reload recovery (2026-11-27)

- **WebGL context loss** (GPU/driver reset): Lime recreates the context
  on restore, but `glcache.js` and the batcher keep state from the old one,
  so `patches.js` counts `webglcontextlost` (`self.__perfGL`) and the
  launcher logs it to `crashes.log` and reloads onto WebGL. Verified with
  `WEBGL_lose_context.loseContext()`: caught in ~2 s, one ~12 s reload.
- **Leak alarm**: memory-log rows carry the biggest image holder
  (`attached_top`, `type:count`), the total, the sweep's count and GL
  losses; the launcher warns once when one actor holds 3,000+ images.
- **Image sweep idle skip**: the ~25 ms reference walk runs only when a big
  actor's image count changed or orphans are waiting (else once a minute).
- **One-reload crash recovery: not possible.** A debugger session still
  attached to a crashed page blocks its reload (Ctrl+R did nothing until
  the session closed, twice), so the old session can't carry the WebGL
  breakpoint across. Reconnecting the moment the page reappears is too
  late: the game has already created its window. Recovery stays Ctrl+R
  then the WebGL reload (~25 s).

### End to end: everything on vs off (2026-11-27)

vSpiritD3 on WebGL. The batching, GL cache, recycle, summoning cache and
image sweep were switched in place, and so was the frame cap. That rules out
a reload, but it also leaves out the Canvas 2D → WebGL switch itself. The
windows were 15 s each, rotating. On this map item drops pile up unless
someone collects them, and actors climbed from 300 to 2,900 during the run,
so only the first two rounds were taken at comparable load (~300–450
actors):

| | fps | main thread | ms/frame | game CPU (cores) |
|---|---|---|---|---|
| stock: all off, uncapped (240 Hz) | 131–133 | 91–93% | 6.9 | 1.54–1.61 |
| all off, 60 cap | 58.7 | 56% | 9.5 | 1.04 |
| all on, 60 cap | 58–59 | 42% | 7.1 | 0.68–0.78 |

- Against stock, all on halves the game's total CPU and cuts the main
  thread from ~92% to 42%. Most of that is the cap. The rest is the
  patches: at the same 60 fps they cost 25% less per frame (9.5 → 7.1 ms)
  and 30% less CPU.
- The later rounds can't be compared, because load rose in every window.
  With 1,100–2,900 actors, all on held 58.6 fps at 1,124 actors. All off
  managed 17–27 fps at 1,500–1,900, and below 7 fps past 2,500.
- Memory can't be compared in place: the patches don't free what is
  already allocated.

Script: the session scratchpad's `bench.py` (not kept in the repo).

## How idleon-perf works

1. Starts `LegendsOfIdleon.exe` with `--remote-debugging-port=9222
   --remote-debugging-address=127.0.0.1` (Steam must be running; the Steam
   launch options are not used), or attaches if it is already running with
   the port. If another program holds 9222 the game gets the next free port;
   only a port `LegendsOfIdleon.exe` itself listens on is ever attached to
   (netstat + tasklist, checked again after launch), and `idleon_perf/cdp.py` refuses
   any non-loopback address. **Until the game closes, any local program can
   control the game page.**
2. Reads N.js through `Debugger.getScriptSource`, finds `Engine.onUpdate`
   by a structural regex (`ENGINE_ANCHOR`; refuses to guess if a game update
   changes it), pauses there once for a few ms and runs `idleon_perf/patches.js`
   with `this` = the engine (it isn't reachable from `window`).
3. Watches every second; re-applies after a page reload (Ctrl+R), and runs
   the crash watch above. Exits when the game closes. Nothing on disk is changed.

Don't wrap the iframe's `requestAnimationFrame` to cap the frame rate: a
first attempt doing that froze drawing for ~12 s. Use Lime's `framePeriod`.

