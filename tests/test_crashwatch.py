"""Crash watch: exit-code naming, the leak/spike summary, the logs, and renderer tracking."""
import csv

from idleon_perf.crashwatch import STILL_ACTIVE, V8_FATAL, CrashWatch, MemoryLog, describe_exit, diagnose, summarize


def test_describe_exit_names_known_codes():
    assert "out of memory" in describe_exit(0xE0000008)
    assert "access violation" in describe_exit(-1073741819)     # 0xC0000005 as a signed int
    assert describe_exit(0x12345678).startswith("0x12345678 unrecognised")
    assert describe_exit(None).startswith("unknown")


def test_summarize_reports_growth_rate_and_peak():
    rows = [{"time": 0.0, "private_mb": 500.0}, {"time": 60.0, "private_mb": 900.0},
            {"time": 120.0, "private_mb": 700.0}]
    line = summarize(rows)
    assert "500 -> 700 MB over 2.0 min" in line
    assert "+100 MB/min" in line and "peak 900 MB" in line
    assert "not enough" in summarize([{"time": 0.0, "private_mb": None}])


def test_memory_log_writes_csv_and_crash_report(tmp_path):
    log = MemoryLog(tmp_path, history=2)
    for i in range(3):
        log.add({"time": 1.7e9 + 10 * i, "scene": "Sushi", "private_mb": 100.0 + i})
    rows = list(csv.DictReader(log.path.open(encoding="utf-8")))
    assert len(rows) == 3 and rows[2]["private_mb"] == "102.0" and rows[0]["scene"] == "Sushi"

    head = log.crash(0xE0000008)
    assert "out of memory" in head and "scene Sushi" in head
    report = (tmp_path / "crashes.log").read_text(encoding="utf-8")
    assert report.count(",Sushi,") == 2         # only the last `history` samples
    assert log.rows == []


def test_memory_log_keeps_the_newest_files(tmp_path):
    for i in range(5):
        (tmp_path / f"memory-2026010{i}-000000.csv").write_text("x")
    MemoryLog(tmp_path, keep_files=3)
    names = sorted(p.name for p in tmp_path.glob("memory-*.csv"))
    assert len(names) == 3 and names[0] == "memory-20260103-000000.csv"


class FakeProcess:
    exits: dict = {}                            # pid -> exit code once dead

    def __init__(self, pid):
        self.pid = pid

    def exit_code(self):
        return self.exits.get(self.pid, STILL_ACTIVE)

    def alive(self):
        return self.exit_code() == STILL_ACTIVE

    def memory_mb(self):
        return (123.0, 456.0)

    def close(self):
        pass


def make_watch(tmp_path, pids, monkeypatch):
    FakeProcess.exits = {}
    monkeypatch.setattr(CrashWatch, "open_process", staticmethod(FakeProcess))
    return CrashWatch(tmp_path, lambda: list(pids))


def test_crash_watch_reports_a_dead_renderer_once(tmp_path, monkeypatch):
    pids = [10]
    w = make_watch(tmp_path, pids, monkeypatch)
    assert w.attach() == 10 and w.check() is None
    FakeProcess.exits[10] = 0xE0000008
    assert w.check() == 0xE0000008
    assert w.attach() is None                   # the dead PID still listed: not re-attached
    assert w.check() is None
    pids[:] = [10, 11]
    assert w.attach() == 11


def test_crash_watch_sample_combines_page_and_process(tmp_path, monkeypatch):
    w = make_watch(tmp_path, [7], monkeypatch)
    w.attach()
    assert w.due()
    row = w.sample({"scene": "Spelunk", "canvases": 3},
                   {"JSHeapUsedSize": 2**30, "JSHeapTotalSize": 2**31, "Nodes": 40})
    assert row["private_mb"] == 123.0 and row["js_heap_used_mb"] == 1024.0
    assert row["scene"] == "Spelunk" and row["dom_nodes"] == 40
    assert not w.due()


def test_diagnose_tells_heap_exhaustion_from_a_size_limit():
    full = [{"time": 0.0, "private_mb": 4000.0, "js_heap_used_mb": 3000.0, "js_heap_limit_mb": 3586}]
    calm = [{"time": t, "private_mb": 1500.0, "js_heap_used_mb": 160.0, "js_heap_limit_mb": 3586}
            for t in (0.0, 10.0)]
    climbing = [{"time": 10.0 * i, "private_mb": 1500.0 + 400 * i, "js_heap_used_mb": 160.0,
                 "js_heap_limit_mb": 3586} for i in range(4)]
    assert "out of JS memory" in diagnose(V8_FATAL, full)
    assert "size limit" in diagnose(V8_FATAL, calm)
    assert "climbing fast" in diagnose(V8_FATAL, climbing)
    assert diagnose(0x1B64, full) is None


def test_heap_warning_fires_once_per_crossing(tmp_path, monkeypatch):
    w = make_watch(tmp_path, [1], monkeypatch)
    row = lambda used: {"js_heap_used_mb": used, "js_heap_limit_mb": 1000}  # noqa: E731
    assert w.heap_warning(row(500)) is None
    assert "800 of 1000 MB" in w.heap_warning(row(800))
    assert w.heap_warning(row(900)) is None
    w.heap_warning(row(600))
    assert w.heap_warning(row(850))


def test_leak_warning_fires_once_per_actor_type(tmp_path, monkeypatch):
    w = make_watch(tmp_path, [1], monkeypatch)
    row = lambda top: {"attached_top": top, "scene": "uAquaaTown", "menu": 0, "menu2": 82}  # noqa: E731
    assert w.leak_warning(row("713:2500")) is None
    assert "713 holds 3,100 images" in w.leak_warning(row("713:3100"))
    assert w.leak_warning(row("713:9000")) is None
    assert w.leak_warning(row("741:3500"))           # another type warns on its own
    w.leak_warning(row("713:1000"))                  # dropped well below: re-armed
    assert w.leak_warning(row("713:3200"))
    assert w.leak_warning({"attached_top": None}) is None


def test_crash_report_can_name_an_event(tmp_path):
    log = MemoryLog(tmp_path)
    log.add({"time": 1.7e9, "scene": "Spelunk", "private_mb": 900.0})
    head = log.crash(None, event="WebGL context lost")
    assert "WebGL context lost; scene Spelunk" in head and "renderer crashed" not in head
