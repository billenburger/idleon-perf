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

While it runs, any program on this PC can connect to that port and control the game page.
Measurements and reasoning: docs/technical-notes.md.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

if __package__:   # `python -m idleon_perf.launcher`, the console script, or the standalone idleon_perf package
    from .cdp import CDP, CDPError, page_ws_url
else:             # run as a plain script
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from idleon_perf.cdp import CDP, CDPError, page_ws_url  # noqa: E402

VERSION = 6
GAME_SCRIPT_RE = r"game/N\.js$"
PATCH_JS = Path(__file__).with_name("patches.js")

WEBGL_JS = Path(__file__).with_name("webgl.js")
GLCACHE_JS = Path(__file__).with_name("glcache.js")
BATCH_JS = Path(__file__).with_name("batch.js")
SUMMONING_JS = Path(__file__).with_name("summoning.js")
SUMMONING_DRAW_JS = Path(__file__).with_name("summoning_draw.js")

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
                     batch: bool = True, atlas: bool = False, summoning: bool = True) -> str:
    """Expression evaluated with `this` = the Stencyl engine; yields a status string.
    The patches that reach into game classes need ``registry``, the Haxe class registry's
    minified name: sprite ``batch``ing (plus the ``atlas``) and the ``summoning`` patches
    (stat lookup cache, battle hit-check fast path)."""
    args = json.dumps({"fps": fps, "recycle": recycle, "version": VERSION})
    parts = [PATCH_JS.read_text(encoding="utf-8").replace("__ARGS__", args)]
    if gl_cache:   # only when the stage actually renders through WebGL
        gl = GLCACHE_JS.read_text(encoding="utf-8").replace("__GL__", "this.root.stage.context3D.gl")
        parts.append(f"(this.root.stage.context3D ? {gl} : 'canvas renderer: no gl cache')")
    if registry and batch:   # batch.js checks for a WebGL stage itself
        parts.append(BATCH_JS.read_text(encoding="utf-8").replace("__ATLAS__", "true" if atlas else "false"))
    if registry and summoning:
        parts += [SUMMONING_JS.read_text(encoding="utf-8"), SUMMONING_DRAW_JS.read_text(encoding="utf-8")]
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
            "return s?{version:s.version,fps:s.fps,recycle:s.recycle,renderer:s.renderer}:null})()")

    def apply(self, fps: float, recycle: bool, gl_cache: bool = True, batch: bool = True,
              atlas: bool = False, summoning: bool = True) -> str | None:
        src = self.game_source()
        line, col, _ = find_anchor(src, ENGINE_ANCHOR)
        registry = class_registry(src) if batch or summoning else None
        return self.eval_at(line, col, build_patch_expr(fps, recycle, gl_cache, registry,
                                                        batch, atlas, summoning))

    def reload_with_webgl(self) -> str | None:
        line, col, expr = build_webgl_expr(self.game_source())
        return self.eval_at(line, col, expr, timeout=60, reload=True)

    def stats(self, prev: dict | None) -> tuple[str, dict]:
        now = self.cdp.evaluate(
            "(()=>{const s=window.frames[0].__idleonPerf;if(!s)return null;const e=s.eng;"
            "const c={};let n=0;for(const it=e.allActors.iterator();it.hasNext();){const a=it.next();"
            "if(!a)continue;n++;c[a.typeID]=(c[a.typeID]||0)+1}"
            "return {t:performance.now(),frames:e.__perfStats.frames,actors:n,drops:c[44]||0,"
            "timers:e.tasks.length}})()")
        m = {x["name"]: x["value"] for x in self.cdp.call("Performance.getMetrics")["metrics"]}
        cur = {**(now or {}), "task": m["TaskDuration"], "ts": m["Timestamp"]}
        if not prev or not now or "frames" not in prev:
            return "", cur
        dt = (cur["t"] - prev["t"]) / 1000
        fps = (cur["frames"] - prev["frames"]) / dt if dt > 0 else 0
        busy = 100 * (cur["task"] - prev["task"]) / max(cur["ts"] - prev["ts"], 1e-6)
        return (f"fps {fps:5.1f}  main-thread {busy:4.0f}%  actors {now['actors']}  "
                f"drops {now['drops']}  timers {now['timers']}"), cur


def connect(port: int, timeout: float) -> CDP:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        url = page_ws_url(port)
        if url:
            return CDP(url)
        time.sleep(1)
    raise TimeoutError(f"no game page on 127.0.0.1:{port} after {timeout:.0f}s")


def game_running() -> bool:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq LegendsOfIdleon.exe", "/NH"],
                         capture_output=True, text=True).stdout
    return "LegendsOfIdleon.exe" in out


def run(argv: list[str] | None = None) -> int:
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
    ap.add_argument("--stats", type=float, default=0, metavar="SECONDS", help="print stats every N seconds")
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--js-flags", default="--max-old-space-size=12288",
                    help="V8 flags passed on launch (default matches the usual Steam launch option)")
    ap.add_argument("--exe", type=Path, help="path to LegendsOfIdleon.exe (default: found via Steam)")
    ap.add_argument("--chrome-arg", action="append", default=[], metavar="FLAG",
                    help="extra Chromium switch for the launch, repeatable "
                         "(e.g. --chrome-arg=--disable-accelerated-2d-canvas)")
    a = ap.parse_args(argv)
    recycle = not a.no_recycle_patch

    if page_ws_url(a.port):
        print(f"Attaching to the running game on port {a.port}.")
    elif game_running():
        print("Idleon is running without the debugging port. Close it, then run idleon-perf again "
              "(it starts the game itself).")
        return 1
    else:
        exe = a.exe or find_game_exe()
        if not exe or not exe.exists():
            print("Couldn't find LegendsOfIdleon.exe; pass --exe.")
            return 1
        print(f"Starting {exe}")
        subprocess.Popen(launch_args(exe, a.port, a.js_flags, a.chrome_arg), cwd=str(exe.parent))

    cdp = connect(a.port, timeout=90)
    s = GameSession(cdp)
    cdp.call("Performance.enable")
    print("Debugging port open on 127.0.0.1 - local programs can control the game while this runs.")

    prev = None
    last_stats = 0.0
    webgl = "off" if a.canvas else "untried"
    try:
        while True:
            st = s.state()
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
            if not st or st.get("version") != VERSION or st.get("fps") != a.fps:
                msg = s.apply(a.fps, recycle, not a.no_gl_cache,   # None until the engine runs
                              not a.no_batch, a.atlas, not a.no_summoning_cache)
                if msg:
                    print(time.strftime("%H:%M:%S"), "patched:", msg)
                    prev = None
            elif a.stats and time.monotonic() - last_stats >= a.stats:
                line, prev = s.stats(prev)
                last_stats = time.monotonic()
                if line:
                    print(time.strftime("%H:%M:%S"), line)
            time.sleep(1 if a.stats else 5)
    except (CDPError, ConnectionError, OSError) as e:
        print(f"Game connection closed ({e}). Exiting.")
        return 0
    except KeyboardInterrupt:
        print("Stopped. Patches stay applied until the game restarts or reloads.")
        return 0


if __name__ == "__main__":
    sys.exit(run())
