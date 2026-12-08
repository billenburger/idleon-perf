"""Pure-logic tests for idleon_perf/ (no game, no sockets)."""
import json
import os
import re
from pathlib import Path

import pytest

from idleon_perf.cdp import decode_frame, encode_frame
from idleon_perf.launcher import (ALCHEMY_POUR_JS, ENGINE_ANCHOR, IMAGESWEEP_JS, PATCH_JS, build_patch_expr, build_webgl_expr, class_registry,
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
    assert expr.count(".call(this, A, ") == 7         # patches, gl cache, batch, 2x summoning, sweep, pour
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


RECYCLE_HARNESS = r"""
const fs = require('fs');
globalThis.self = globalThis;
globalThis.HTMLCanvasElement = class {};
globalThis.document = { createElement() { return {}; } };
const P = {
  addTask(t) { this.tasks.push(t); },
  recycleActor(e) { for (const t of this.tasks) if (t.actor === e) t.done = true; e.recycled = true; },
  draw() {},
};
const eng = Object.create(P);
eng.tasks = [];
eng.root = { stage: { window: { application: { __backend: {} }, context: { type: 'webgl' } } } };
const src = fs.readFileSync(process.argv[2], 'utf8').replace('(this, __ARGS__)', '(this, {"fps": 60, "recycle": true, "version": 1})');
const msg = new Function('return (\n' + src + '\n)').call(eng);
let visited = 0;
const filter = Array.prototype.filter;
Array.prototype.filter = function (f) { visited += this.length; return filter.call(this, f); };
const a = {}, b = {};
for (let i = 0; i < 2000; i++) eng.addTask({ actor: a });                 // 2000 live timers on one actor
const liveVisits = visited;
for (let i = 0; i < 3000; i++) { const t = { actor: b }; eng.addTask(t); t.done = true; }   // short-lived
const maxB = b.__perfTasks.length;
eng.recycleActor(a);
Array.prototype.filter = filter;
console.log(JSON.stringify({ msg, liveVisits, maxB, aDone: eng.tasks.filter(t => t.actor === a && !t.done).length,
                             aList: a.__perfTasks.length, bAlive: eng.tasks.filter(t => t.actor === b).length }));
"""


def test_recycle_index_is_amortised_for_actors_with_many_timers(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node not installed")
    harness = tmp_path / "harness.js"
    harness.write_text(RECYCLE_HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(harness), str(PATCH_JS)], capture_output=True, text=True,
                                    check=True).stdout)
    assert "recycleActor patched" in out["msg"]
    assert out["liveVisits"] < 4 * 2000      # compacting at a fixed 64 walked ~3.9M entries here
    assert out["maxB"] <= 64                   # finished timers are still dropped
    assert out["aDone"] == 0 and out["aList"] == 0
    assert out["bAlive"] == 3000               # another actor's timers untouched by the recycle


def test_patch_expr_alchemy_pour_needs_the_registry():
    assert "__perfPour" in build_patch_expr(60, True, registry="A")
    assert "__perfPour" not in build_patch_expr(60, True)                        # no registry
    assert "__perfPour" not in build_patch_expr(60, True, registry="A", alchemy_pour=False)


# A stand-in for ActorEvents_232 shaped like the game's code: the pour tick calls decant once per
# unit, each decant ends with the "z" recount, which rebuilds the two owned-item maps. The same
# pour runs on an unpatched copy and a patched copy, and everything they end with is compared.
POUR_HARNESS = r"""
const fs = require('fs');
globalThis.self = globalThis;
const src = fs.readFileSync(process.argv[2], 'utf8');
const patch = (eng, C) => new Function('__CLASSES__', 'return (\n' + src + '\n)').call(eng, {"scripts.ActorEvents_232": C});
function makeGame(opts, decant) {
  const G = { counts: 0 }, log = [];
  const helper = { shout(m) { if (m === '_customEvent_CountInventory') G.counts++; } };
  function l() { this.h = {}; }
  const C = function () { this.liquid = 1000; this.lv = 0; this.level = 0; this.n = 0; this.reads = [];
    this._TRIGGERtext = ''; this._ItemsAndStorageOWNED = new l; this._JustStorageOWNED = new l; };
  Object.assign(C.prototype, new Function('G', 'helper', 'l', 'opts', 'log', `return {
    _event_liquidboosthold: function(e){for(var t=Math.min(this.n++,40),i=0;i<t;i++)this._customEvent_decant()},
    _customEvent_decant: ${decant || `function(){if(1<=this.liquid){for(this.liquid-=1,this.lv+=1;this.lv>=7;)this.lv-=7,this.level++;this._TRIGGERtext="z",this._customEvent_PostOfficeIMG();opts.read&&0==this.liquid%5&&this.reads.push(this._ItemsAndStorageOWNED.h.Liquid1);opts.other&&0==this.liquid%9&&(this._TRIGGERtext="a",this._customEvent_PostOfficeIMG())}}`},
    _customEvent_PostOfficeIMG: function(){var e;if(-1!=this._TRIGGERtext.indexOf("a"))log.push(this._ItemsAndStorageOWNED.h.Liquid1);else if(-1!=this._TRIGGERtext.indexOf("z")){for(helper.shout("_customEvent_CountInventory"),this._ItemsAndStorageOWNED=new l,this._JustStorageOWNED=new l,e=0;1>e;)e++;this._ItemsAndStorageOWNED.h.Liquid1=this.liquid,this._JustStorageOWNED.h.Liquid1=this.liquid,opts.impure&&(this._ItemsAndStorageOWNED.h.n=G.counts)}}
  }`)(G, helper, l, opts, log));
  const actors = [], eng = { tasks: [{ toExecute() {} }],
    allActors: { iterator() { let i = 0; return { hasNext: () => i < actors.length, next: () => actors[i++] }; } } };
  let fid = 50;                  // Haxe's bind: one cached closure per method id and instance
  const w = (e, t) => { if (t.__id__ == null) t.__id__ = fid++;
    const c = e.hx__closures__ || (e.hx__closures__ = {}); return c[t.__id__] || (c[t.__id__] = t.bind(e)); };
  const add = () => {            // the behaviour's init: it recounts long before runPeriodically(20, w(...))
    const inst = new C();
    inst._TRIGGERtext = 'z'; inst._customEvent_PostOfficeIMG(); inst._TRIGGERtext = '';
    const task = { toExecute: w(inst, inst._event_liquidboosthold), interval: 20, repeats: true };
    eng.tasks.push(task);
    actors.push({ behaviors: { getBehavior: n => n === 'ActorEvents_232' ? inst : null } });
    return { inst, task };
  };
  return { C, G, log, eng, add };
}
const play = (x, ticks) => { for (let i = 0; i < ticks; i++) x.task.toExecute(x.task); };
const state = (g, x) => JSON.stringify({ liquid: x.inst.liquid, lv: x.inst.lv, level: x.inst.level, reads: x.inst.reads,
  maps: [x.inst._ItemsAndStorageOWNED.h, x.inst._JustStorageOWNED.h], trig: x.inst._TRIGGERtext, log: g.log });
const out = {};

const opts = { read: true, other: true };
const v = makeGame(opts), vx = v.add(); play(vx, 80);
const p = makeGame(opts), px = p.add();
const origRecount = p.C.prototype._customEvent_PostOfficeIMG, origHold = p.C.prototype._event_liquidboosthold;
out.msg = patch(p.eng, p.C);
play(px, 80);
out.same = state(v, vx) === state(p, px);
out.counts = [v.G.counts, p.G.counts];
const S = self.__perfPour;
out.stats = { ticks: S.ticks, deferred: S.deferred, earlyReads: S.earlyReads, checks: S.checks, mismatches: S.mismatches, on: S.on };
// an instance created after the patch (a map change, or patched at the title screen)
const v2 = v.add(), p2 = p.add(), c0 = [v.G.counts, p.G.counts];
play(v2, 30); play(p2, 30);
out.lateSame = state(v, v2) === state(p, p2);
out.lateCounts = [v.G.counts - c0[0], p.G.counts - c0[1]];
out.instances = S.instances;
S.uninstall();
out.restored = px.task.toExecute === px.inst.hx__closures__[origHold.__id__]
  && p.C.prototype._event_liquidboosthold === origHold && p.C.prototype._customEvent_PostOfficeIMG === origRecount
  && 'value' in Object.getOwnPropertyDescriptor(px.inst, '_ItemsAndStorageOWNED')
  && 'value' in Object.getOwnPropertyDescriptor(p2.inst, '_ItemsAndStorageOWNED')
  && !px.inst.__perfPourSeen && !p2.inst.__perfPourSeen && !self.__perfPour;
const c1 = p.G.counts; p2.inst.n = 10; play(p2, 1);
out.lateOffPerUnit = p.G.counts - c1;           // its task keeps the patched handler, which passes through

// a recount that isn't a pure function of the game state: the self-check turns the patch off
const q = makeGame({ impure: true }), qx = q.add();
patch(q.eng, q.C);
qx.inst.liquid = 1e6;
play(qx, 120);                                   // 119 pouring ticks: the 64th recount is checked
out.impure = { mismatches: self.__perfPour.mismatches, on: self.__perfPour.on };
const before = q.G.counts; qx.inst.liquid = 1000; qx.inst.n = 10; play(qx, 1);
out.impure.offPerUnit = q.G.counts - before;     // 10 units, 10 recounts once off
self.__perfPour.uninstall();

// a game build whose decant no longer ends with the recount: left alone
const r = makeGame({}, 'function(){this.liquid-=1}');
out.changed = patch(r.eng, r.C);
console.log(JSON.stringify(out));
"""


def test_alchemy_pour_matches_the_game_with_one_recount_per_tick(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node not installed")
    harness = tmp_path / "harness.js"
    harness.write_text(POUR_HARNESS, encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(harness), str(ALCHEMY_POUR_JS)], capture_output=True, text=True,
                                    check=True).stdout)
    assert out["msg"] == "alchemy pour on (1 live)"
    assert out["same"] and out["lateSame"]            # same liquid, levels, maps, mid-tick reads, call order
    vanilla, patched = out["counts"]
    assert vanilla == 1001 and patched < vanilla / 3  # init's + one per unit vs about one per tick
    assert out["stats"]["deferred"] > 0 and out["stats"]["earlyReads"] > 0
    assert out["stats"]["checks"] >= 1 and out["stats"]["mismatches"] == 0 and out["stats"]["on"]
    late_vanilla, late_patched = out["lateCounts"]
    assert late_vanilla == 435 and late_patched < late_vanilla / 3   # created after the patch, still coalesced
    assert out["instances"] == 2
    assert out["restored"] and out["lateOffPerUnit"] == 10
    assert out["impure"] == {"mismatches": 1, "on": False, "offPerUnit": 10}
    assert out["changed"] == "alchemy pour: game code changed, not patched"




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


GERMAN_NETSTAT = """
Aktive Verbindungen

  Proto  Lokale Adresse         Remoteadresse          Status           PID
  TCP    127.0.0.1:9222         0.0.0.0:0              ABHÖREN          18476
  TCP    127.0.0.1:9222         127.0.0.1:50211        HERGESTELLT      18476
"""


def test_listening_ports_reads_translated_netstat():
    from idleon_perf.launcher import listening_ports
    assert listening_ports(GERMAN_NETSTAT) == {9222: 18476}
    assert listening_ports(NETSTAT) == {135: 1180, 9222: 18476, 49664: 1032}


def test_parse_game_pids_reads_tasklist_csv():
    from idleon_perf.launcher import parse_game_pids
    csv_text = ('"LegendsOfIdleon.exe","18476","Console","1","312,004 K"\n'
                '"LegendsOfIdleon.exe","20112","Console","1","98,120 K"\n'
                '"chrome.exe","999","Console","1","10 K"\n')
    assert parse_game_pids(csv_text) == {18476, 20112}
    assert parse_game_pids("INFO: No tasks are running which match the specified criteria.") == set()


def test_choose_port_only_attaches_to_the_game():
    from idleon_perf.launcher import choose_port
    game = {18476, 20112}
    assert choose_port(None, {9222: 18476}, game) == ("attach", 9222)
    assert choose_port(None, {9230: 20112}, game) == ("attach", 9230)      # started with --port 9230
    assert choose_port(9230, {9222: 18476, 9230: 18476}, game) == ("attach", 9230)
    assert choose_port(None, {135: 1180}, game) == ("closed", None)        # running, no port
    assert choose_port(None, {}, set()) == ("start", 9222)
    # a browser (or anything else) on 9222 is never attached to; the game starts on a free port
    assert choose_port(None, {9222: 777, 9223: 778}, set()) == ("start", 9224)
    assert choose_port(9222, {9222: 777}, set()) == ("busy", 9222)
    assert choose_port(9300, {9222: 777}, set()) == ("start", 9300)


def test_a_foreign_port_is_never_patched(monkeypatch, capsys):
    import idleon_perf.launcher as launcher
    monkeypatch.setattr(launcher, "scan_ports", lambda: ({9222: 777}, set()))
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: pytest.fail("connected to a foreign port"))
    monkeypatch.setattr(launcher, "start_game", lambda *a: pytest.fail("started on a taken port"))
    assert launcher.run(["--port", "9222"]) == 1
    assert "in use by another program" in capsys.readouterr().out


def test_starts_on_a_free_port_when_9222_is_taken(monkeypatch):
    import idleon_perf.launcher as launcher
    seen = {}
    monkeypatch.setattr(launcher, "scan_ports", lambda: ({9222: 777}, set()))
    monkeypatch.setattr(launcher, "start_game", lambda args, cwd: seen.setdefault("args", args))
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: (_ for _ in ()).throw(SystemExit(0)))
    with pytest.raises(SystemExit):
        launcher.run(["--exe", __file__])
    assert "--remote-debugging-port=9223" in seen["args"]


def test_stops_if_the_port_is_not_the_game_after_launch(monkeypatch, capsys):
    import idleon_perf.launcher as launcher
    seen = []

    class FakeCDP:
        def close(self):
            seen.append("closed")

        def call(self, *a, **k):
            pytest.fail("used a connection to a port that isn't the game")
    monkeypatch.setattr(launcher, "scan_ports", lambda: ({}, set()))
    monkeypatch.setattr(launcher, "start_game", lambda args, cwd: None)
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: FakeCDP())
    monkeypatch.setattr(launcher, "port_is_the_game", lambda port: False)
    assert launcher.run(["--exe", __file__]) == 1
    assert seen == ["closed"] and "Stopping without patching" in capsys.readouterr().out


def test_cdp_only_connects_to_this_pc(monkeypatch):
    from idleon_perf.cdp import CDP, CDPError
    monkeypatch.setattr("socket.create_connection", lambda *a, **k: pytest.fail("opened a socket"))
    for url in ("ws://203.0.113.5:9222/devtools/page/x", "ws://evil.example:9222/devtools/page/x",
                "http://127.0.0.1:9222/x"):
        with pytest.raises(CDPError):
            CDP(url)


def test_no_address_outside_this_pc_in_the_package():
    """Tripwire: every URL in the shipped code points at 127.0.0.1."""
    import idleon_perf.launcher as launcher
    pkg = Path(launcher.__file__).parent
    for f in sorted(pkg.glob("*.py")) + sorted(pkg.glob("*.js")):
        if f.name == "build_release.py":
            continue
        for m in re.finditer(r"\b(?:https?|wss?)://([^\s\"'/:]*)", f.read_text(encoding="utf-8")):
            assert m.group(1) in ("", "127.0.0.1"), (f.name, m.group(0))


def test_tidy_hides_the_user_name(monkeypatch):
    import idleon_perf.launcher as launcher
    monkeypatch.setattr(launcher.Path, "home", staticmethod(lambda: Path(r"C:\Users\Someone")))
    assert (launcher.tidy(r"C:\Users\Someone\Desktop\idleon-perf\idleon-perf-logs")
            == r"%USERPROFILE%\Desktop\idleon-perf\idleon-perf-logs")
    assert launcher.tidy(r"D:\SteamLibrary\x.exe") == r"D:\SteamLibrary\x.exe"


def test_check_changes_nothing(monkeypatch, capsys):
    import idleon_perf.launcher as launcher
    monkeypatch.setattr(launcher, "scan_ports", lambda: ({}, set()))
    monkeypatch.setattr(launcher, "start_game", lambda *a: pytest.fail("--check started the game"))
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: pytest.fail("--check connected"))
    assert launcher.run(["--check", "--exe", __file__]) == 0
    out = capsys.readouterr().out
    assert "would start it" in out and "Nothing was changed" in out


def test_unexpected_errors_explain_themselves(monkeypatch, capsys):
    import idleon_perf.launcher as launcher
    monkeypatch.setattr(launcher, "scan_ports", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert launcher.run([]) == 2
    out = capsys.readouterr()
    assert "unexpected error" in out.out and "boom" in out.err


def test_no_personal_v8_flags_by_default(monkeypatch):
    import idleon_perf.launcher as launcher
    seen = {}
    monkeypatch.setattr(launcher, "scan_ports", lambda: ({}, set()))
    monkeypatch.setattr(launcher, "start_game", lambda args, cwd: seen.setdefault("args", args))
    monkeypatch.setattr(launcher, "connect", lambda *a, **k: (_ for _ in ()).throw(SystemExit(0)))
    with pytest.raises(SystemExit):
        launcher.run(["--exe", __file__])
    assert not any(a.startswith("--js-flags") for a in seen["args"])
