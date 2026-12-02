"""Pure-logic tests for idleon_perf/ (no game, no sockets)."""
import json
import os
import re
from pathlib import Path

import pytest

from idleon_perf.cdp import decode_frame, encode_frame
from idleon_perf.launcher import (ENGINE_ANCHOR, IMAGESWEEP_JS, build_patch_expr, build_webgl_expr, class_registry,
                           compiled_at_global, find_anchor, launch_args, library_dirs,
                           utf16_position, webgl_step)

# A trimmed copy of the real minified Stencyl Engine.onUpdate (2026-11 build).
ENGINE_SNIPPET = ('x={},foo:function(){},onUpdate:function(e){var t=(e=ib.getTimer())-this.lastTime;'
                  '200<=t&&(t=200),this.acc+=t}')


def test_utf16_position_counts_astral_chars_twice():
    src = "ab\U0001F600cd\nxy\U0001F600z"
    assert utf16_position(src, 0) == (0, 0)
    assert utf16_position(src, src.index("c")) == (0, 4)   # emoji = 2 UTF-16 units
    assert utf16_position(src, src.index("z")) == (1, 4)   # column resets per line


def test_find_anchor_points_inside_the_function_body():
    line, col, m = find_anchor(ENGINE_SNIPPET, ENGINE_ANCHOR)
    assert line == 0
    assert ENGINE_SNIPPET[col:].startswith("var t=(e=ib.getTimer())")
    assert m.group(1) == "e"


def test_find_anchor_survives_renamed_minified_identifiers():
    renamed = ENGINE_SNIPPET.replace("(e)", "(q)").replace("(e=ib.", "(q=zz.").replace("var t", "var k")
    _, col, _ = find_anchor(renamed, ENGINE_ANCHOR)
    assert renamed[col:].startswith("var k=(q=zz.getTimer())")


def test_find_anchor_refuses_ambiguous_or_missing_matches():
    with pytest.raises(LookupError):
        find_anchor("nothing here", ENGINE_ANCHOR)
    with pytest.raises(LookupError):
        find_anchor(ENGINE_SNIPPET + ENGINE_SNIPPET, ENGINE_ANCHOR)


WINDOW_SNIPPET = ('A["openfl.display.Stage"]=Wj,Wj.__name__="openfl.display.Stage";'
                  'var Xb=function(e){this.imeCompositionActive=!1,this.unusedTouchesPool=new Ca}')


def test_webgl_expr_resolves_minified_names():
    line, col, expr = build_webgl_expr(WINDOW_SNIPPET)
    assert WINDOW_SNIPPET[col:].startswith("this.imeCompositionActive")
    assert 'A["openfl.display.Stage"]' in expr and "e.__attributes" in expr
    assert "__CLASSES__" not in expr and "__WIN__" not in expr


def test_webgl_expr_refuses_ambiguous_class_registry():
    with pytest.raises(LookupError):
        build_webgl_expr(WINDOW_SNIPPET + ';B["openfl.display.Stage"]=Zz')


def test_patch_expr_substitutes_args():
    expr = build_patch_expr(60, True)
    assert "__ARGS__" not in expr and "__GL__" not in expr
    assert re.search(r'\{\\"fps\\": 60, \\"recycle\\": true, \\"version\\": \d+\}', expr)   # JSON in a JS string
    assert "this.root.stage.context3D.gl" in expr          # gl cache guarded on a GL stage


def test_patch_expr_can_leave_out_gl_cache():
    assert "__perfCache" not in build_patch_expr(60, True, gl_cache=False)


def test_patch_expr_class_patches_need_the_registry():
    bare = build_patch_expr(60, True)
    assert "__perfBatch" not in bare and "__perfSumm" not in bare
    expr = build_patch_expr(60, True, registry="A")
    assert "__perfBatch" in expr and "__perfSumm" in expr and "__perfHits" in expr
    assert expr.count(".call(this, A, ") == 6         # patches, gl cache, batch, 2x summoning, sweep
    assert expr.rstrip().endswith("].join('; ')")
    assert "__ATLAS__" not in expr and "atlasOn: false" in expr
    assert "atlasOn: true" in build_patch_expr(60, True, registry="A", atlas=True)


def test_patch_expr_class_patches_can_be_left_out():
    expr = build_patch_expr(60, True, registry="A", batch=False)
    assert "__perfBatch" not in expr and "__perfSumm" in expr
    no_summ = build_patch_expr(60, True, registry="A", summoning=False)
    assert "__perfSumm" not in no_summ and "__perfHits" not in no_summ


def test_patches_are_compiled_at_global_scope():
    # code compiled by the debugger's evaluate is never optimized: the breakpoint only calls it
    expr = compiled_at_global("(function (eng, A) { return 1 })(this, __CLASSES__)", "Zq")
    assert expr.startswith("(0, eval)(") and ".call(this, Zq, function (__x) { return eval(__x) })" in expr
    body = json.loads(expr[len("(0, eval)("):expr.index(").call(")])
    assert body.startswith("(function (__CLASSES__, __RESOLVE__) { return (\n")
    assert body.endswith("\n) })")                     # a leading // comment can't swallow the return
    assert "undefined, function" in compiled_at_global("1", None)


def test_webgl_reload_happens_once_and_falls_back_to_canvas():
    assert webgl_step("untried", "canvas") == ("reload", "pending")
    assert webgl_step("pending", "webgl") == ("none", "ok")
    assert webgl_step("ok", "canvas") == ("reload", "pending")      # a Ctrl+R after it worked
    # WebGL couldn't start: Lime drew with Canvas 2D; say so once and never reload again
    assert webgl_step("pending", "canvas") == ("failed", "failed")
    assert webgl_step("failed", "canvas") == ("none", "failed")
    assert webgl_step("off", "canvas") == ("none", "off")            # --canvas


def test_class_registry_finds_the_minified_name():
    assert class_registry(WINDOW_SNIPPET) == "A"
    with pytest.raises(LookupError):
        class_registry("no registry here")


def test_library_dirs_parses_libraryfolders_vdf():
    vdf = '"libraryfolders"\n{\n "0"\n {\n  "path"\t\t"C:\\\\Program Files (x86)\\\\Steam"\n }\n' \
          ' "1"\n {\n  "path"\t\t"D:\\\\SteamLibrary"\n }\n}'
    assert library_dirs(vdf) == [Path(r"C:\Program Files (x86)\Steam"), Path(r"D:\SteamLibrary")]


def test_launch_args_bind_debug_port_to_localhost():
    args = launch_args(Path("Game.exe"), 9222, "--max-old-space-size=12288")
    assert "--remote-debugging-port=9222" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert args[-1] == "--js-flags=--max-old-space-size=12288"
    assert not any(a.startswith("--js-flags") for a in launch_args(Path("G.exe"), 1, ""))


def test_launch_args_pass_extra_chromium_flags():
    args = launch_args(Path("G.exe"), 1, "", ["--disable-accelerated-2d-canvas", "ignore-gpu-blocklist"])
    assert args[-2:] == ["--disable-accelerated-2d-canvas", "--ignore-gpu-blocklist"]


@pytest.mark.parametrize("size", [0, 5, 125, 126, 65535, 65536, 200_000])
def test_ws_frame_roundtrip_all_length_encodings(size):
    payload = os.urandom(size)
    frame = encode_frame(payload, b"\x01\x02\x03\x04")
    (opcode, fin, got), rest = decode_frame(frame + b"extra")
    assert (opcode, fin, got, rest) == (1, True, payload, b"extra")


def test_ws_decode_waits_for_complete_frame():
    frame = encode_frame(b"x" * 300, b"abcd")
    for cut in (1, 3, 8, len(frame) - 1):
        assert decode_frame(frame[:cut]) == (None, frame[:cut])


def test_patch_expr_image_sweep_is_on_by_default():
    assert "__perfSweep" in build_patch_expr(60, True)
    assert "__perfSweep" not in build_patch_expr(60, True, image_sweep=False)


SWEEP_HARNESS = r"""
const fs = require('fs');
let now = 0, tick = null;
globalThis.performance = { now: () => now };
globalThis.setInterval = (f) => { tick = f; return 1; };
globalThis.clearInterval = () => {};
globalThis.self = globalThis;
const parent = { removed: [], removeChild(x) { this.removed.push(x.id); x.parent = null; } };
const img = (id, alpha) => ({ id, __alpha: alpha, parent });
const imgs = [];
for (let i = 0; i < 400; i++) imgs.push(img(i, 0));            // orphans: hidden, unreferenced
const held = img(1000, 0), shown = img(1001, 1);                  // hidden but referenced; visible
imgs.push(held, shown);
const keep = [];
for (let i = 0; i < 400; i++) { const x = img(5000 + i, 1); keep.push(x); imgs.push(x); }   // stay over 300
const script = { _UI: [[held]], _Map: { h: { k: shown } }, _Keep: keep };
const actor = { typeID: 713, attachedImages: imgs, behaviors: { behaviors: [{ script }] } };
const eng = { allActors: { iterator() { let i = 0; const l = [actor]; return { hasNext: () => i < l.length, next: () => l[i++] }; } },
              behaviors: { behaviors: [] } };
const msg = new Function('return (\n' + fs.readFileSync(process.argv[2], 'utf8') + '\n)').call(eng);
tick();                       // first sighting: nothing removed yet
const first = parent.removed.length;
now = 25000; tick();          // 25 s later: the orphans go
const runsBefore = self.__perfSweep.skipped;
now = 35000; tick();          // nothing changed since: skipped
const skippedIdle = self.__perfSweep.skipped - runsBefore;
actor.attachedImages.push(img(2000, 0)); now = 45000; tick();   // a new image: walked again
console.log(JSON.stringify({ msg, first, removed: parent.removed.length,
                             left: actor.attachedImages.map(x => x.id).filter(id => id < 5000),
                             sweepRemoved: self.__perfSweep.removed, skippedIdle,
                             pendingAfterNew: self.__perfSweep.pending }));
"""


def test_image_sweep_removes_only_old_unreferenced_hidden_images(tmp_path):
    import json
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node not installed")
    harness = tmp_path / "harness.js"
    harness.write_text(SWEEP_HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(harness), str(IMAGESWEEP_JS)], capture_output=True, text=True,
                                    check=True).stdout)
    assert out["msg"] == "image sweep on"
    assert out["first"] == 0
    assert out["removed"] == 400 and out["sweepRemoved"] == 400
    assert out["left"] == [1000, 1001, 2000]
    assert out["skippedIdle"] == 1 and out["pendingAfterNew"] == 1




NETSTAT = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1180
  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       18476
  TCP    127.0.0.1:9222         127.0.0.1:50211        ESTABLISHED     18476
  TCP    127.0.0.1:50211        127.0.0.1:9222         ESTABLISHED     5452
  TCP    [::]:49664             [::]:0                 LISTENING       1032
"""


def test_listening_pid_finds_the_listener_not_a_client():
    from idleon_perf.launcher import listening_pid
    assert listening_pid(NETSTAT, 9222) == 18476
    assert listening_pid(NETSTAT, 49664) == 1032
    assert listening_pid(NETSTAT, 50211) is None      # only a client connection, nobody listening
    assert listening_pid(NETSTAT, 9333) is None


def test_the_game_starts_detached_with_its_output_discarded(monkeypatch):
    import subprocess
    import idleon_perf.launcher as launcher
    seen = {}
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kw: seen.update(kw) or "proc")
    assert launcher.start_game(["Game.exe"], Path(".")) == "proc"
    for stream in ("stdin", "stdout", "stderr"):
        assert seen[stream] is subprocess.DEVNULL
    if os.name == "nt":
        assert seen["creationflags"] & subprocess.DETACHED_PROCESS


def test_refuses_to_patch_a_port_that_is_not_the_game(monkeypatch, capsys):
    import idleon_perf.launcher as launcher
    monkeypatch.setattr(launcher, "page_ws_url", lambda port: "ws://127.0.0.1/devtools/page/x")
    monkeypatch.setattr(launcher, "port_owner", lambda port: "chrome.exe")
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: pytest.fail("connected to a foreign port"))
    assert launcher.run([]) == 1
    assert "other than Idleon" in capsys.readouterr().out


def test_no_personal_v8_flags_by_default(monkeypatch):
    import idleon_perf.launcher as launcher
    seen = {}
    monkeypatch.setattr(launcher, "page_ws_url", lambda port: None)
    monkeypatch.setattr(launcher, "browser_ws_url", lambda port: None)
    monkeypatch.setattr(launcher, "game_running", lambda: False)
    monkeypatch.setattr(launcher, "start_game", lambda args, cwd: seen.setdefault("args", args))
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: (_ for _ in ()).throw(SystemExit(0)))
    with pytest.raises(SystemExit):
        launcher.run(["--exe", __file__])
    assert not any(a.startswith("--js-flags") for a in seen["args"])
