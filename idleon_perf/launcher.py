"""idleon-perf: start the Idleon Steam client with performance patches, and keep them applied.

    idleon-perf                 start (or attach to) the game, cap drawing at 60 fps, patch the engine,
                                and draw with OpenFL's WebGL renderer + sprite batching (reloads the
                                page once; if WebGL can't start, the game stays on Canvas 2D)
    idleon-perf --canvas        keep the game's own Canvas 2D renderer
    idleon-perf --fps 120       different cap (0 = the game's default: every monitor refresh)
    idleon-perf --stats 10      also print fps / CPU / actor counts every 10 s

Nothing on disk is modified: the game is launched with Chrome's remote-debugging port (bound to
127.0.0.1) and the patches are applied in memory over that connection. Leave this running —
it re-applies the patches if the page reloads (Ctrl+R) and exits when the game closes.

Until the game closes, any program on this PC can connect to that port and control the game page.
Measurements and reasoning: docs/technical-notes.md.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import platform
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

if __package__:   # `python -m idleon_perf.launcher`, the console script, or the standalone idleon_perf package
    from .cdp import CDP, CDPError, browser_ws_url, page_ws_url, renderer_pids
    from .crashwatch import PAGE_SAMPLE_JS, CrashWatch, post_ctrl_r
else:             # run as a plain script
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from idleon_perf.cdp import CDP, CDPError, browser_ws_url, page_ws_url, renderer_pids  # noqa: E402
    from idleon_perf.crashwatch import PAGE_SAMPLE_JS, CrashWatch, post_ctrl_r  # noqa: E402

VERSION = 13
GAME_SCRIPT_RE = r"game/N\.js$"
PATCH_JS = Path(__file__).with_name("patches.js")

WEBGL_JS = Path(__file__).with_name("webgl.js")
GLCACHE_JS = Path(__file__).with_name("glcache.js")
BATCH_JS = Path(__file__).with_name("batch.js")
SUMMONING_JS = Path(__file__).with_name("summoning.js")
SUMMONING_DRAW_JS = Path(__file__).with_name("summoning_draw.js")
IMAGESWEEP_JS = Path(__file__).with_name("imagesweep.js")
ALCHEMY_POUR_JS = Path(__file__).with_name("alchemy_pour.js")

# Stencyl Engine.onUpdate: `this` is the engine. Matched structurally, not by minified names.
ENGINE_ANCHOR = re.compile(r"onUpdate:function\((\w+)\)\{var \w+=\(\1=\w+\.getTimer\(\)\)-this\.lastTime")
# lime HTML5Window constructor: runs before the render context and the OpenFL Stage exist.
WINDOW_ANCHOR = re.compile(r"function\((\w+)\)\{this\.imeCompositionActive=!1,this\.unusedTouchesPool=")
# Haxe's class registry: A["openfl.display.Stage"]=Wj (found by literal search, then walking back
# over the identifier - a leading \w+ regex goes quadratic on the bundle's long data runs)
CLASSES_KEY = '["openfl.display.Stage"]='


# ---------------------------------------------------------------- pure helpers (unit-tested)

def utf16_position(source: str, index: int) -> tuple[int, int]:
    """(line, column) of code-point ``index`` as V8 counts them: columns in UTF-16 units."""
    line = source.count("\n", 0, index)
    start = source.rfind("\n", 0, index) + 1
    col = sum(2 if ord(ch) > 0xFFFF else 1 for ch in source[start:index])
    return line, col


def find_anchor(source: str, pattern: re.Pattern) -> tuple[int, int, re.Match]:
    """Locate the single match of ``pattern``; return the (line, col) just inside its ``{``."""
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise LookupError(f"expected exactly one match for {pattern.pattern!r}, found {len(matches)}"
                          " - the game was probably updated; see docs/technical-notes.md")
    m = matches[0]
    brace = source.index("{", m.start()) + 1
    line, col = utf16_position(source, brace)
    return line, col, m


def compiled_at_global(src: str, registry: str | None) -> str:
    """Expression for the Engine.onUpdate breakpoint that runs ``src`` compiled at global scope.

    Code compiled by Debugger.evaluateOnCallFrame is compiled for debug-evaluate and never
    optimized: a numeric loop ran ~1000x slower than the same loop compiled any other way, for
    good (measured 2026-11-27). So the breakpoint only calls each patch. Its source is compiled
    by an indirect eval and gets what it needs from the paused frame as arguments:
    ``__CLASSES__`` (the Haxe class registry), ``__RESOLVE__`` (evaluates an expression in the
    game's module scope; only idleon_perf/summoning_draw.js needs it) and `this` (the engine)."""
    fn = "(function (__CLASSES__, __RESOLVE__) { return (\n" + src + "\n) })"
    return (f"(0, eval)({json.dumps(fn)}).call(this, {registry or 'undefined'}, "
            "function (__x) { return eval(__x) })")


def build_patch_expr(fps: float, recycle: bool, gl_cache: bool = True, registry: str | None = None,
                     batch: bool = True, atlas: bool = False, summoning: bool = True,
                     image_sweep: bool = True, alchemy_pour: bool = True) -> str:
    """Expression evaluated with `this` = the Stencyl engine; yields a status string.
    The patches that reach into game classes need ``registry``, the Haxe class registry's
    minified name: sprite ``batch``ing (plus the ``atlas``), the ``summoning`` patches
    (stat lookup cache, battle hit-check fast path) and ``alchemy_pour`` (one inventory
    recount per pour tick while DECANT is held, not one per unit). ``image_sweep`` removes
    images the game attached and then lost (the spelunking floor-tile leak)."""
    args = json.dumps({"fps": fps, "recycle": recycle, "version": VERSION})
    parts = [PATCH_JS.read_text(encoding="utf-8").replace("__ARGS__", args)]
    if gl_cache:   # only when the stage actually renders through WebGL
        gl = GLCACHE_JS.read_text(encoding="utf-8").replace("__GL__", "this.root.stage.context3D.gl")
        parts.append(f"(this.root.stage.context3D ? {gl} : 'canvas renderer: no gl cache')")
    if registry and batch:   # batch.js checks for a WebGL stage itself
        parts.append(BATCH_JS.read_text(encoding="utf-8").replace("__ATLAS__", "true" if atlas else "false"))
    if registry and summoning:
        parts += [SUMMONING_JS.read_text(encoding="utf-8"), SUMMONING_DRAW_JS.read_text(encoding="utf-8")]
    if image_sweep:
        parts.append(IMAGESWEEP_JS.read_text(encoding="utf-8"))
    if registry and alchemy_pour:
        parts.append(ALCHEMY_POUR_JS.read_text(encoding="utf-8"))
    return "[\n" + ",\n".join(compiled_at_global(p, registry) for p in parts) + "\n].join('; ')"


def webgl_step(attempt: str, renderer: str | None) -> tuple[str, str]:
    """Decide what to do about the WebGL renderer, given the patched page's ``renderer``.

    ``attempt`` is "off" (--canvas), "untried", "pending" (a WebGL reload was just made), "ok" or
    "failed". Returns (action, new attempt) with action "reload", "failed" or "none". If WebGL
    can't start, Lime falls back to Canvas 2D by itself; this keeps the launcher from reloading
    the page forever after that. A Ctrl+R after WebGL worked gets the WebGL reload again."""
    if attempt in ("off", "failed"):
        return "none", attempt
    if renderer == "webgl":
        return "none", "ok"
    if attempt == "pending":
        return "failed", "failed"
    return "reload", "pending"


def class_registry(source: str) -> str:
    """Minified name of Haxe's class registry (the `A` in A["openfl.display.Stage"]=Wj)."""
    classes, i = [], source.find(CLASSES_KEY)
    while i != -1:
        j = i
        while j > 0 and (source[j - 1].isalnum() or source[j - 1] in "_$"):
            j -= 1
        classes.append(source[j:i])
        i = source.find(CLASSES_KEY, i + 1)
    if len(set(classes)) != 1 or not classes[0]:
        raise LookupError(f"can't identify the Haxe class registry (found {sorted(set(classes))})")
    return classes[0]


def build_webgl_expr(source: str) -> tuple[int, int, str]:
    """(line, col, expression) for the WebGL switch, resolved against this build of N.js."""
    line, col, m = find_anchor(source, WINDOW_ANCHOR)
    expr = (WEBGL_JS.read_text(encoding="utf-8")
            .replace("__CLASSES__", class_registry(source)).replace("__WIN__", m.group(1)))
    return line, col, expr


def library_dirs(vdf_text: str) -> list[Path]:
    return [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf_text)]


def find_game_exe() -> Path | None:
    candidates = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            steam = Path(winreg.QueryValueEx(k, "SteamPath")[0])
        vdf = steam / "steamapps" / "libraryfolders.vdf"
        candidates.append(steam)
        if vdf.exists():
            candidates += library_dirs(vdf.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    for lib in candidates:
        exe = lib / "steamapps" / "common" / "Legends of Idleon" / "LegendsOfIdleon.exe"
        if exe.exists():
            return exe
    return None


def launch_args(exe: Path, port: int, js_flags: str, extra: list[str] = ()) -> list[str]:
    args = [str(exe), f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1"]
    if js_flags:
        args.append(f"--js-flags={js_flags}")
    for flag in extra:
        args.append(flag if flag.startswith("--") else f"--{flag}")
    return args


# ---------------------------------------------------------------- live session

class GameSession:
    def __init__(self, cdp: CDP):
        self.cdp = cdp
        self._script: tuple[str, str] | None = None   # (scriptId, source)

    def game_source(self, timeout: float = 30.0) -> str:
        """Source of the game's N.js, exactly as V8 parsed it."""
        if self._script:
            return self._script[1]
        self.cdp.call("Debugger.enable")
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                ev = self.cdp.wait_event("Debugger.scriptParsed", timeout=deadline - time.monotonic())
                if ev and re.search(GAME_SCRIPT_RE, ev["params"].get("url", "")):
                    sid = ev["params"]["scriptId"]
                    src = self.cdp.call("Debugger.getScriptSource", scriptId=sid)["scriptSource"]
                    self._script = (sid, src)
                    return src
            raise TimeoutError("game script N.js never appeared")
        finally:
            self.cdp.call("Debugger.disable")
            self.cdp.events.clear()

    def eval_at(self, line: int, col: int, expr: str, timeout: float = 10.0, reload: bool = False):
        """Pause once at (line, col) of N.js, evaluate ``expr`` in that frame, resume.
        With ``reload``, reload the page after setting the breakpoint (for code that only runs
        at startup)."""
        self.cdp.call("Debugger.enable")
        bp = self.cdp.call("Debugger.setBreakpointByUrl", urlRegex=GAME_SCRIPT_RE,
                           lineNumber=line, columnNumber=col)["breakpointId"]
        try:
            if reload:
                self.cdp.send("Page.reload")
            ev = self.cdp.wait_event("Debugger.paused", timeout)
            if ev is None:
                return None
            frame = ev["params"]["callFrames"][0]["callFrameId"]
            r = self.cdp.call("Debugger.evaluateOnCallFrame", callFrameId=frame,
                              expression=expr, returnByValue=True)
            if "exceptionDetails" in r:
                ex = r["exceptionDetails"]
                raise CDPError(ex.get("exception", {}).get("description") or ex.get("text"))
            return r["result"].get("value")
        finally:
            self.cdp.call("Debugger.removeBreakpoint", breakpointId=bp)
            try:
                self.cdp.call("Debugger.resume")
            except CDPError:
                pass  # not paused (timed out)
            self.cdp.call("Debugger.disable")
            self.cdp.events.clear()

    def state(self) -> dict | None:
        return self.cdp.evaluate(
            "(()=>{const w=window.frames[0];const s=w&&w.__idleonPerf;"
            "return s?{version:s.version,fps:s.fps,recycle:s.recycle,renderer:s.renderer,"
            "glLost:(w.__perfGL||{}).lost||0}:null})()")

    def apply(self, fps: float, recycle: bool, gl_cache: bool = True, batch: bool = True,
              atlas: bool = False, summoning: bool = True, image_sweep: bool = True,
              alchemy_pour: bool = True) -> str | None:
        src = self.game_source()
        line, col, _ = find_anchor(src, ENGINE_ANCHOR)
        registry = class_registry(src) if batch or summoning or alchemy_pour else None
        return self.eval_at(line, col, build_patch_expr(fps, recycle, gl_cache, registry, batch, atlas,
                                                        summoning, image_sweep, alchemy_pour))

    def reload_with_webgl(self) -> str | None:
        line, col, expr = build_webgl_expr(self.game_source())
        return self.eval_at(line, col, expr, timeout=60, reload=True)

    def metrics(self) -> dict:
        """Performance metrics. A reload can leave the domain off (no metrics): turn it back on."""
        m = {x["name"]: x["value"] for x in self.cdp.call("Performance.getMetrics")["metrics"]}
        if "TaskDuration" not in m:
            self.cdp.call("Performance.enable")
            m = {x["name"]: x["value"] for x in self.cdp.call("Performance.getMetrics")["metrics"]}
        return m

    def stats(self, prev: dict | None) -> tuple[str, dict]:
        now = self.cdp.evaluate(
            "(()=>{const s=window.frames[0].__idleonPerf;if(!s)return null;const e=s.eng;"
            "const c={};let n=0;for(const it=e.allActors.iterator();it.hasNext();){const a=it.next();"
            "if(!a)continue;n++;c[a.typeID]=(c[a.typeID]||0)+1}"
            "return {t:performance.now(),frames:e.__perfStats.frames,actors:n,drops:c[44]||0,"
            "timers:e.tasks.length,swept:(window.frames[0].__perfSweep||{}).removed}})()")
        m = self.metrics()
        cur = {**(now or {}), "task": m.get("TaskDuration"), "ts": m.get("Timestamp")}
        if not prev or not now or "frames" not in prev or None in (cur["task"], prev["task"]):
            return "", cur
        dt = (cur["t"] - prev["t"]) / 1000
        fps = (cur["frames"] - prev["frames"]) / dt if dt > 0 else 0
        busy = 100 * (cur["task"] - prev["task"]) / max(cur["ts"] - prev["ts"], 1e-6)
        return (f"fps {fps:5.1f}  main-thread {busy:4.0f}%  actors {now['actors']}  "
                f"drops {now['drops']}  timers {now['timers']}"
                + (f"  swept {now['swept']}" if now.get("swept") else "")), cur


def connect(port: int, timeout: float, poll: float = 1.0) -> CDP:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        url = page_ws_url(port)
        if url:
            return CDP(url)
        time.sleep(poll)
    raise TimeoutError(f"no game page on 127.0.0.1:{port} after {timeout:.0f}s")


def recover(s: GameSession, port: int) -> GameSession:
    """Reload the page after a renderer crash and return a session on it.

    A crashed page leaves the debugging port, and a debugger still attached to it blocks the
    reload (measured 2026-11-27), so close the session and press Ctrl+R in the game window. The
    main loop then re-applies the patches and makes the WebGL reload. (Catching the new page's
    window constructor to get WebGL in the same reload was tried: the page only reappears on
    the port after the game has passed that point.) Falls back to asking the player."""
    s.cdp.close()
    new = None
    for attempt in range(2):
        time.sleep(2)
        if not post_ctrl_r():
            break
        try:
            new = GameSession(connect(port, timeout=20, poll=0.2))
            break
        except TimeoutError:
            continue
    if new is None:
        print("   Couldn't reload the game by itself; press Ctrl+R in the game window.")
        new = GameSession(connect(port, timeout=24 * 3600))
    else:
        print(time.strftime("%H:%M:%S"), "reloaded the game page; re-applying patches...")
    new._script = s._script                      # same N.js; saves re-reading 10 MB of source
    new.cdp.call("Performance.enable")
    return new


GAME_EXE = "LegendsOfIdleon.exe"
DEFAULT_PORT = 9222
# Windows creation flags: the game gets no console of its own and isn't in ours, so its log lines
# (achievements, Steam, Chromium) don't fill this window, and Ctrl+C here doesn't kill the game.
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def release() -> str:
    return f"0.{VERSION}.0"


def tidy(path) -> str:
    """A path for the console with the user's profile folder shortened, so a pasted log or a
    screenshot doesn't carry their Windows user name."""
    text, home = str(path), str(Path.home())
    if home and text.lower().startswith(home.lower()):
        return "%USERPROFILE%" + text[len(home):]
    return text


def start_game(args: list[str], cwd: Path) -> subprocess.Popen:
    return subprocess.Popen(args, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=DETACHED, close_fds=True)


def listening_ports(netstat: str) -> dict[int, int]:
    """{port: pid} for every TCP socket listening in `netstat -ano -p TCP` output.

    A listening socket is told by its foreign address (0.0.0.0:0 / [::]:0) as well as by the
    State column, because Windows translates that column ("ABHÖREN", "ÉCOUTE", ...)."""
    found: dict[int, int] = {}
    for line in netstat.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0] != "TCP":
            continue
        if parts[3] != "LISTENING" and parts[2] not in ("0.0.0.0:0", "[::]:0"):
            continue
        try:
            found.setdefault(int(parts[1].rsplit(":", 1)[-1]), int(parts[-1]))
        except ValueError:
            pass
    return found


def listening_pid(netstat: str, port: int) -> int | None:
    """PID listening on 127.0.0.1:port (or any address) in `netstat -ano -p TCP` output."""
    return listening_ports(netstat).get(port)


def parse_game_pids(tasklist_csv: str) -> set[int]:
    """PIDs of the game's processes in `tasklist /FO CSV /NH` output."""
    pids = set()
    for row in csv.reader(io.StringIO(tasklist_csv)):
        if len(row) >= 2 and row[0].lower() == GAME_EXE.lower():
            try:
                pids.add(int(row[1]))
            except ValueError:
                pass
    return pids


def _run_quiet(args: list[str]) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, errors="replace").stdout
    except OSError:
        return ""


def game_pids() -> set[int]:
    return parse_game_pids(_run_quiet(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}", "/NH", "/FO", "CSV"]))


def scan_ports() -> tuple[dict[int, int], set[int]]:
    """({port: pid} of everything listening on TCP, the game's PIDs)."""
    return listening_ports(_run_quiet(["netstat", "-ano", "-p", "TCP"])), game_pids()


def process_name(pid: int) -> str | None:
    out = _run_quiet(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"]).strip()
    return out.split(",")[0].strip('"') if out.startswith('"') else None


def choose_port(requested: int | None, listening: dict[int, int], game: set[int]) -> tuple[str, int | None]:
    """What to do about the debugging port. Returns (action, port):

    - ("attach", p): the game is running and listening on p (``requested`` if it's one of them).
    - ("closed", None): the game is running without a debugging port.
    - ("busy", p): the game isn't running and the ``requested`` port belongs to another program.
    - ("start", p): start the game on p, ``requested`` or 9222 or the next port nobody uses.
    Only ports the game's own processes listen on are ever attached to: another program with a
    debugging port (a browser, an editor) would otherwise get the patches."""
    mine = sorted(p for p, pid in listening.items() if pid in game)
    if mine:
        for p in (requested, DEFAULT_PORT):
            if p in mine:
                return "attach", p
        return "attach", mine[0]
    if game:
        return "closed", None
    if requested is not None:
        return ("busy", requested) if requested in listening else ("start", requested)
    port = DEFAULT_PORT
    while port in listening:
        port += 1
    return "start", port


def port_is_the_game(port: int) -> bool:
    """Only ever send patches to Idleon: something else (a browser or another app started with a
    debugging port) may be on that port, and the launcher would run its code there."""
    listening, game = scan_ports()
    return listening.get(port) in game


def check(a) -> int:
    """--check: report what idleon-perf would do, change nothing."""
    ok = sys.version_info >= (3, 10)
    print(f"Python {platform.python_version()}: " + ("OK" if ok else "too old, idleon-perf needs 3.10 or newer"))
    exe = a.exe or find_game_exe()
    if exe and exe.exists():
        print(f"Game: {tidy(exe)}")
    else:
        print("Game: not found through Steam. Pass its location with --exe PATH.")
    listening, game = scan_ports()
    action, port = choose_port(a.port, listening, game)
    if action == "attach":
        state = None
        try:
            url = page_ws_url(port)
            if url:
                c = CDP(url, timeout=5)
                try:
                    state = GameSession(c).state()
                finally:
                    c.close()
        except (CDPError, OSError):
            pass
        patched = (f"patched by idleon-perf 0.{state['version']}.0" if state and state.get("version")
                   else "not patched yet")
        print(f"Running: yes, debugging port 127.0.0.1:{port}, {patched}.")
    elif action == "closed":
        print("Running: yes, but WITHOUT the debugging port. Close the game, then start idleon-perf; "
              "it starts the game itself.")
    elif action == "busy":
        print(f"Running: no. Port {port} is taken by {process_name(listening[port]) or 'another program'}; "
              "leave --port out and idleon-perf picks a free one.")
    else:
        print(f"Running: no. idleon-perf would start it with the debugging port on 127.0.0.1:{port}.")
    print("Nothing was changed.")
    return 0 if ok else 1


def run(argv: list[str] | None = None) -> int:
    try:
        return _run(argv)
    except Exception:   # last resort, so the window explains itself instead of vanishing
        print()
        print("idleon-perf stopped on an unexpected error. The game itself is fine; close it and start "
              "again through idleon-perf if anything looks wrong. If this keeps happening, please open "
              "an issue on GitHub with the text below:")
        traceback.print_exc()
        return 2


def _run(argv: list[str] | None) -> int:
    ap = argparse.ArgumentParser(prog="idleon-perf", description=__doc__.split("\n\n")[0])
    ap.add_argument("--fps", type=float, default=60, help="draw-rate cap; 0 = game default (default 60)")
    ap.add_argument("--no-recycle-patch", action="store_true", help="skip the Engine.recycleActor patch")
    ap.add_argument("--canvas", action="store_true",
                    help="keep the game's own Canvas 2D renderer (no WebGL, batching or GL cache)")
    ap.add_argument("--webgl", action="store_true", help=argparse.SUPPRESS)   # the default since 0.6
    ap.add_argument("--no-gl-cache", action="store_true",
                    help="don't filter redundant WebGL calls")
    ap.add_argument("--no-batch", action="store_true",
                    help="draw each sprite separately (OpenFL's own WebGL path)")
    ap.add_argument("--atlas", action="store_true",
                    help="EXPERIMENTAL: pack small sprite textures into shared pages "
                         "(~4 draws/frame, but no measured gain over batching alone)")
    ap.add_argument("--no-summoning-cache", action="store_true",
                    help="leave the summoning battle unpatched: no stat lookup cache or hit-check"
                         " fast path (see idleon_perf/summoning*.js)")
    ap.add_argument("--no-image-sweep", action="store_true",
                    help="don't remove images the game attached and then lost (the spelunking "
                         "floor-tile leak; see idleon_perf/imagesweep.js)")
    ap.add_argument("--no-alchemy-pour", action="store_true",
                    help="leave alchemy's DECANT hold unpatched: one full inventory recount per unit "
                         "poured (see idleon_perf/alchemy_pour.js)")
    ap.add_argument("--stats", type=float, default=0, metavar="SECONDS", help="print stats every N seconds")
    ap.add_argument("--no-crash-watch", action="store_true",
                    help="don't log memory, record white-screen crashes or reload after them")
    ap.add_argument("--no-auto-reload", action="store_true",
                    help="record white-screen crashes but don't reload the page (press Ctrl+R yourself)")
    ap.add_argument("--log-dir", type=Path, default=Path("idleon-perf-logs"),
                    help="where the memory logs and crashes.log go (default: ./idleon-perf-logs)")
    ap.add_argument("--port", type=int, default=None,
                    help=f"debugging port (default: {DEFAULT_PORT}, or the next free one)")
    ap.add_argument("--js-flags", default="", help=argparse.SUPPRESS)
    ap.add_argument("--check", action="store_true",
                    help="check Python, the game and the debugging port, change nothing, and exit")
    ap.add_argument("--exe", type=Path, help="path to LegendsOfIdleon.exe (default: found via Steam)")
    ap.add_argument("--chrome-arg", action="append", default=[], metavar="FLAG",
                    help="extra Chromium switch for the launch, repeatable "
                         "(e.g. --chrome-arg=--disable-accelerated-2d-canvas)")
    a = ap.parse_args(argv)
    recycle = not a.no_recycle_patch
    print(f"idleon-perf {release()} - patches the game in memory; no files are changed.")
    if a.check:
        return check(a)

    action, port = choose_port(a.port, *scan_ports())
    if action == "busy":
        print(f"Port {port} is in use by another program. Leave --port out and idleon-perf picks a "
              "free one.")
        return 1
    if action == "closed":
        print("Idleon is running without the debugging port idleon-perf needs. Close the game, then "
              "run idleon-perf again; it starts the game for you.")
        return 1
    a.port = port
    if action == "attach":
        if page_ws_url(port):
            print(f"Attaching to the running game (port {port}).")
        elif browser_ws_url(port):
            print("The game is running but its page is gone (a white screen?). Reloading it.")
            if not post_ctrl_r():
                print("Couldn't find the game window; press Ctrl+R in it.")
    else:
        exe = a.exe or find_game_exe()
        if not exe or not exe.exists():
            print("Couldn't find LegendsOfIdleon.exe through Steam. Is the game installed? If it is, "
                  r'pass its location, e.g. idleon-perf.bat --exe "D:\Games\Legends of Idleon\LegendsOfIdleon.exe"')
            return 1
        print(f"Starting Legends of Idleon: {tidy(exe)}")
        start_game(launch_args(exe, port, a.js_flags, a.chrome_arg), exe.parent)

    s = GameSession(connect(port, timeout=90))
    if not port_is_the_game(port):   # something else grabbed the port before the game did
        s.cdp.close()
        print(f"Port {port} isn't the game's. Stopping without patching anything.")
        return 1
    s.cdp.call("Performance.enable")
    print(f"The game's debugging port is open on 127.0.0.1:{port} until the game closes. Only this "
          "PC can reach it, but any program on this PC can use it to control the game.")

    watch = None
    if not a.no_crash_watch:
        watch = CrashWatch(a.log_dir, lambda: renderer_pids(a.port))
        watch.attach()
        print(f"Crash watch on: memory log {tidy(watch.log.path.resolve())}")

    prev = None
    last_stats = 0.0
    ready = False
    webgl = "off" if a.canvas else "untried"
    try:
        while True:
            if watch:
                code = watch.check()
                if code is not None:
                    time.sleep(1)            # a closing game takes its renderer down first
                    if not browser_ws_url(a.port):
                        print("The game closed, and its debugging port with it. Exiting.")
                        return 0
                    if code == 0:            # replaced by a new renderer, not a crash
                        watch.attach()
                        continue
                    print(time.strftime("%H:%M:%S"), watch.log.crash(code))
                    print(f"   report: {tidy((watch.log.dir / 'crashes.log').resolve())}")
                    if a.no_auto_reload:
                        print("   Press Ctrl+R in the game window to reload it.")
                        s.cdp.close()
                        script, s = s._script, GameSession(connect(a.port, timeout=24 * 3600))
                        s._script = script
                        s.cdp.call("Performance.enable")
                    else:
                        s = recover(s, a.port)
                    while watch.attach() is None:
                        time.sleep(2)
                    prev = None
                    continue
            try:
                st = s.state()
            except (CDPError, OSError):
                if watch and watch.proc:     # died mid-call (handled above next pass), or
                    continue                 # busy: a page near its memory limit stalls in GC
                raise
            if watch and st and watch.due():
                try:
                    page = s.cdp.evaluate(PAGE_SAMPLE_JS)
                except CDPError:            # mid-reload: log the process memory anyway
                    page = None
                row = watch.sample(page, s.metrics())
                for warning in (watch.heap_warning(row), watch.leak_warning(row)):
                    if warning:
                        print(time.strftime("%H:%M:%S"), warning)
            if st and st.get("glLost"):              # GPU reset: the GL caches are stale now
                print(time.strftime("%H:%M:%S"), "WebGL context lost (a graphics driver reset?); "
                      "reloading the game page.")
                if watch:
                    print("  ", watch.log.crash(None, event="WebGL context lost"))
                if webgl in ("off", "failed"):
                    s.cdp.call("Page.reload")
                else:
                    s.reload_with_webgl()
                    webgl = "pending"
                prev = None
                time.sleep(5)
                continue
            if st:
                action, webgl = webgl_step(webgl, st.get("renderer"))
                if action == "reload":
                    print(time.strftime("%H:%M:%S"), "reloading the game page with the WebGL renderer...")
                    print("  ", s.reload_with_webgl())
                    time.sleep(5)
                    continue
                if action == "failed":
                    print(time.strftime("%H:%M:%S"), "WebGL didn't start on this PC; the game is drawing "
                          "with Canvas 2D (the other patches still apply). Use --canvas to skip the attempt.")
            # patched and past the one-time WebGL reload: nothing more will happen to the page
            if not ready and st and st.get("version") == VERSION and webgl in ("ok", "off", "failed"):
                ready = True
                print("Ready. Leave this window open while you play; it closes itself when the game does.")
            if not st or st.get("version") != VERSION or st.get("fps") != a.fps:
                msg = s.apply(a.fps, recycle, not a.no_gl_cache,   # None until the engine runs
                              not a.no_batch, a.atlas, not a.no_summoning_cache,
                              not a.no_image_sweep, not a.no_alchemy_pour)
                if msg:
                    print(time.strftime("%H:%M:%S"), "patched:", msg)
                    prev = None
                if os.environ.get("IDLEON_PERF_DEBUG"):
                    print(time.strftime("%H:%M:%S"), f"[debug] apply ran: page state {st!r} -> {bool(msg)}")
            elif a.stats and time.monotonic() - last_stats >= a.stats:
                line, prev = s.stats(prev)
                last_stats = time.monotonic()
                mem = watch.memory_mb() if watch else None
                if line:
                    print(time.strftime("%H:%M:%S"), line + (f"  renderer {mem[0]:.0f} MB" if mem else ""))
            time.sleep(1 if a.stats or watch else 5)
    except (CDPError, ConnectionError, OSError) as e:
        print(f"Game connection closed ({e}). Exiting.")
        return 0
    except KeyboardInterrupt:
        print("Stopped. The patches stay on until the game restarts or reloads, and the debugging "
              "port stays open until you close the game.")
        return 0


if __name__ == "__main__":
    sys.exit(run())
