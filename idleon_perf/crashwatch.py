"""Crash watch: why does the game page white-screen, and get it back without a restart.

A white screen is the game's renderer process dying while Electron's main process lives on
(Ctrl+R brings it back). Players hit it in grid minigames (spelunking, sushi, sneaking) deep in
the game, but the client has crash reporting off and Windows logs nothing, so the cause is
unknown. The launcher holds a handle to the renderer process, which gives:

- a memory log: every 10 s one CSV row with the renderer's private memory, the JS heap, live
  canvases, the scene and the open menu, so a slow leak looks different from a sudden spike;
- the crash reason: the dead process's exit code (out of memory vs a real crash), written to
  crashes.log with the last few minutes of samples;
- recovery: a crashed page drops out of the debugging port (nothing left to reload through it),
  so the launcher posts Ctrl+R to the game window, then re-applies its patches.
"""
from __future__ import annotations

import csv
import ctypes
import sys
import time
from pathlib import Path

STILL_ACTIVE = 0x103

# Chromium / Windows process exit codes worth naming (base/process/kill.h, ntstatus.h)
EXIT_CODES = {
    0: "exited normally",
    STILL_ACTIVE: "still running",
    0xE0000008: "out of memory (Chromium's OOM exception)",
    0xC0000005: "access violation (a Chromium/GPU driver crash)",
    0x80000003: "breakpoint: Chromium crashed itself on purpose (a failed CHECK, often out of memory in V8 or Skia)",
    0xC00000FD: "stack overflow",
    0xC0000409: "fast fail / stack buffer overrun (a Chromium security check)",
    0xC000001D: "illegal instruction (Chromium's IMMEDIATE_CRASH)",
    0xC0000017: "no memory (Windows refused an allocation)",
    0x40010004: "killed by the debugger",
    1: "terminated (exit code 1: killed or a fatal error)",
}

FIELDS = ["time", "scene", "menu", "menu2", "private_mb", "working_set_mb", "js_heap_used_mb",
          "js_heap_total_mb", "dom_nodes", "canvases", "canvas_mpx", "actors"]

# One sample of the page. Plain Runtime.evaluate: compiled normally, runs every 10 s.
PAGE_SAMPLE_JS = """(()=>{const w=window.frames[0];const s=w&&w.__idleonPerf;if(!s)return null;const e=s.eng;
const r={scene:null,menu:null,menu2:null,canvases:null,canvas_mpx:null,actors:null};
try{r.scene=e.scene&&e.scene.name}catch(_){}
try{r.menu=e.getGameAttribute("MenuType");r.menu2=e.getGameAttribute("MenuType2")}catch(_){}
try{let n=0;for(const it=e.allActors.iterator();it.hasNext();)if(it.next())n++;r.actors=n}catch(_){}
const c=w.__perfCanvases;if(c){let n=0,px=0;const live=[];for(const ref of c.refs){const v=ref.deref();
if(v){n++;px+=v.width*v.height;live.push(ref)}}c.refs=live;r.canvases=n;r.canvas_mpx=Math.round(px/1e4)/100}
return r})()"""


def describe_exit(code: int | None) -> str:
    if code is None:
        return "unknown (couldn't read the exit code)"
    code &= 0xFFFFFFFF
    return f"0x{code:08X} {EXIT_CODES.get(code, 'unrecognised exit code')}"


def summarize(rows: list[dict]) -> str:
    """One line on how memory moved over ``rows`` (oldest first): leak vs spike."""
    mem = [(r["time"], r["private_mb"]) for r in rows if r.get("private_mb") not in (None, "")]
    if len(mem) < 2:
        return "not enough memory samples before the crash"
    (t0, m0), (t1, m1) = mem[0], mem[-1]
    peak = max(m for _, m in mem)
    span = max(t1 - t0, 1e-9)
    return (f"renderer private memory {m0:.0f} -> {m1:.0f} MB over {span / 60:.1f} min "
            f"({(m1 - m0) / span * 60:+.0f} MB/min), peak {peak:.0f} MB")


class RendererProcess:
    """A handle to the renderer process: memory now, exit code once it's gone (Windows)."""

    def __init__(self, pid: int):
        self.pid = pid
        self.handle = None
        if sys.platform != "win32":
            return
        from ctypes import wintypes
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self._k32.OpenProcess.restype = wintypes.HANDLE
        # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION | SYNCHRONIZE
        self.handle = self._k32.OpenProcess(0x1000 | 0x0400 | 0x00100000, False, pid) or None

    def exit_code(self) -> int | None:
        if not self.handle:
            return None
        from ctypes import wintypes
        code = wintypes.DWORD()
        return code.value if self._k32.GetExitCodeProcess(self.handle, ctypes.byref(code)) else None

    def alive(self) -> bool:
        code = self.exit_code()
        return code is None or code == STILL_ACTIVE

    def memory_mb(self) -> tuple[float, float] | None:
        """(private, working set) in MB."""
        if not self.handle:
            return None
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                    "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                    "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]
        p = PMC()
        p.cb = ctypes.sizeof(p)
        if not self._psapi.GetProcessMemoryInfo(self.handle, ctypes.byref(p), p.cb):
            return None
        return p.PrivateUsage / 2**20, p.WorkingSetSize / 2**20

    def close(self):
        if self.handle:
            self._k32.CloseHandle(self.handle)
            self.handle = None


class MemoryLog:
    """A CSV per launcher run, plus crashes.log; keeps the last ``history`` samples in memory."""

    def __init__(self, log_dir: Path, history: int = 30, keep_files: int = 20):
        self.dir = Path(log_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        for old in sorted(self.dir.glob("memory-*.csv"))[:-(keep_files - 1) or None]:
            old.unlink(missing_ok=True)
        self.path = self.dir / time.strftime("memory-%Y%m%d-%H%M%S.csv")
        self.rows: list[dict] = []
        self.history = history
        with self.path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(FIELDS)

    def add(self, row: dict) -> None:
        self.rows = (self.rows + [row])[-self.history:]
        with self.path.open("a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([_cell(row.get(k)) for k in FIELDS])

    def crash(self, exit_code: int | None) -> str:
        """Append a crash report to crashes.log; return its first line."""
        last = self.rows[-1] if self.rows else {}
        head = (f"{time.strftime('%Y-%m-%d %H:%M:%S')}  renderer crashed: {describe_exit(exit_code)}; "
                f"scene {last.get('scene')}, menu {last.get('menu')}/{last.get('menu2')}")
        lines = [head, "  " + summarize(self.rows), "  last samples (oldest first):",
                 "    " + ",".join(FIELDS)]
        lines += ["    " + ",".join(_cell(r.get(k)) for k in FIELDS) for r in self.rows]
        with (self.dir / "crashes.log").open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n\n")
        self.rows = []
        return head


class CrashWatch:
    """Tracks the renderer process and samples memory. ``find_pids`` lists renderer PIDs."""

    def __init__(self, log_dir: Path, find_pids, sample_every: float = 10.0):
        self.log = MemoryLog(log_dir)
        self.find_pids = find_pids
        self.every = sample_every
        self.proc: RendererProcess | None = None
        self._next = 0.0

    open_process = staticmethod(RendererProcess)   # tests swap in a fake

    def attach(self) -> int | None:
        """(Re)attach to the current renderer; its PID, or None while there is none."""
        pids = self.find_pids()
        if self.proc and self.proc.pid in pids and self.proc.alive():
            return self.proc.pid
        if self.proc:
            self.proc.close()
            self.proc = None
        for pid in pids:                  # a crashed renderer can linger in the list briefly
            proc = self.open_process(pid)
            if proc.alive():
                self.proc = proc
                return pid
            proc.close()
        return None

    def check(self) -> int | None:
        """The renderer's exit code if it has died since the last check, else None."""
        if not self.proc:
            self.attach()
            return None
        if self.proc.alive():
            return None
        code = self.proc.exit_code()
        self.proc.close()
        self.proc = None
        return code if code is not None else -1

    def memory_mb(self) -> tuple[float, float] | None:
        return self.proc.memory_mb() if self.proc else None

    def due(self) -> bool:
        return time.monotonic() >= self._next

    def sample(self, page: dict | None, metrics: dict) -> dict:
        self._next = time.monotonic() + self.every
        mem = self.memory_mb()
        row = {**(page or {}), "time": time.time(),
               "private_mb": round(mem[0], 1) if mem else None,
               "working_set_mb": round(mem[1], 1) if mem else None,
               "js_heap_used_mb": round(metrics.get("JSHeapUsedSize", 0) / 2**20, 1) or None,
               "js_heap_total_mb": round(metrics.get("JSHeapTotalSize", 0) / 2**20, 1) or None,
               "dom_nodes": metrics.get("Nodes")}
        self.log.add(row)
        return row


def post_ctrl_r(title: str = "Legends Of Idleon") -> bool:
    """Press Ctrl+R in the game window without focusing it or touching the real keyboard.

    Posted key messages carry no modifier state (Chromium reads Ctrl from the thread's keyboard
    state), so attach to the window's input thread and mark Ctrl down there for the moment the
    keys are handled. Returns False if the window isn't found."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes
    u = ctypes.WinDLL("user32")
    k = ctypes.WinDLL("kernel32")
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(h, _):
        n = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        if buf.value == title and u.IsWindowVisible(h):
            found.append(h)
        return True

    u.EnumWindows(each, 0)
    if not found:
        return False
    hwnd = found[0]
    me, them = k.GetCurrentThreadId(), u.GetWindowThreadProcessId(hwnd, None)
    attached = bool(u.AttachThreadInput(me, them, True))
    saved = (ctypes.c_ubyte * 256)()
    u.GetKeyboardState(saved)
    keys = (ctypes.c_ubyte * 256).from_buffer_copy(bytes(saved))
    keys[0x11] = keys[0xA2] = 0x80                     # VK_CONTROL, VK_LCONTROL
    u.SetKeyboardState(keys)
    try:
        for msg, vk, lp in ((0x100, 0x11, 0x001D0001), (0x100, 0x52, 0x00130001),
                            (0x101, 0x52, 0xC0130001)):
            u.PostMessageW(hwnd, msg, vk, lp)
            time.sleep(0.05)
        time.sleep(0.5)                                # the window handles the keys meanwhile
    finally:
        u.SetKeyboardState(saved)
        u.PostMessageW(hwnd, 0x101, 0x11, 0xC01D0001)
        if attached:
            u.AttachThreadInput(me, them, False)
    return True


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return time.strftime("%H:%M:%S", time.localtime(v)) if v > 1e9 else f"{v:.1f}"
    return str(v)
