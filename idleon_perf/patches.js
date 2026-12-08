// Injected into the game's iframe by idleon_perf/launcher.py, evaluated with `this` = the Stencyl
// Engine (we pause in Engine.onUpdate to get it — it isn't reachable from window).
// __ARGS__ is replaced with a JSON object: {fps, recycle, version}.
// Every patch keeps the game's behaviour; see docs/technical-notes.md.
(function (eng, args) {
  const w = eng.root.stage.window;            // lime Window
  const backend = w.application.__backend;    // lime HTML5Application
  const P = Object.getPrototypeOf(eng);
  const out = [];

  // 1. Frame cap. The game asks for 65 fps but Lime treats >=60 as "every
  //    requestAnimationFrame", i.e. the monitor's refresh rate (240 Hz here). Lime's own
  //    limiter only engages through framePeriod. Game logic is a fixed 10 ms step, so this
  //    changes how often the screen is drawn, never game speed.
  if (args.fps > 0) { backend.framePeriod = 1000 / args.fps; out.push('fps cap ' + args.fps); }
  else { backend.framePeriod = -1; out.push('fps uncapped'); }

  // 2. Engine.recycleActor cancels the actor's timers by scanning EVERY pending timer
  //    (O(all tasks); 40k with a pile of ground drops = 14% of CPU). Index timers per actor
  //    instead and mark them done — Engine.update already skips and drops `done` tasks, and
  //    removed tasks never ran again in the original either.
  if (args.recycle && !P.__perfRecycle) {
    const origAdd = P.addTask, origRecycle = P.recycleActor;
    // An actor's list drops finished timers when it reaches twice its live count (at least 64):
    // amortised O(1) per add. Compacting at a fixed 64 re-filtered on every add once an actor
    // held 64+ live timers (some hold hundreds), O(n^2) over its life.
    const track = t => {
      if (!t || !t.actor) return;
      const a = t.actor;
      let l = a.__perfTasks || (a.__perfTasks = []);
      if (l.length >= (a.__perfTasksCap || 64)) {
        l = a.__perfTasks = l.filter(x => !x.done);
        a.__perfTasksCap = Math.max(64, 2 * l.length);
      }
      l.push(t);
    };
    for (const t of eng.tasks) track(t);
    P.addTask = function (t) { track(t); return origAdd.call(this, t); };
    P.recycleActor = function (e) {
      if (e == null || e.recycled) return origRecycle.call(this, e);
      const real = this.tasks, temp = [];
      this.tasks = temp;          // original's scan now walks only tasks added during the call
      try { origRecycle.call(this, e); }
      finally {
        this.tasks = real;
        for (const t of temp) if (t.actor !== e) real.push(t);
        const own = e.__perfTasks;
        if (own) { for (const t of own) t.done = true; e.__perfTasks = []; e.__perfTasksCap = 0; }
      }
    };
    P.__perfRecycle = { origAdd, origRecycle };
    out.push('recycleActor patched (' + eng.tasks.length + ' timers indexed)');
  }

  // 3. Frame counter for --stats (Engine.postUpdate draws once per rendered frame).
  if (!P.__perfDraw) {
    const origDraw = P.draw;
    P.draw = function () { const s = this.__perfStats; if (s) s.frames++; return origDraw.apply(this, arguments); };
    P.__perfDraw = origDraw;
  }
  eng.__perfStats = eng.__perfStats || { frames: 0 };

  // 4. Crash watch: remember every canvas the game creates from here on, weakly (no canvas is
  //    kept alive by this), so the launcher's memory log can count the live ones and their
  //    pixels. OpenFL's Canvas 2D path makes a canvas per text field and vector shape.
  if (!self.__perfCanvases && typeof WeakRef === 'function') {
    const C = self.__perfCanvases = { refs: [], next: 1024 };
    const doc = document, origCreate = doc.createElement;
    doc.createElement = function (tag, opts) {
      const el = origCreate.call(this, tag, opts);
      if (el instanceof HTMLCanvasElement) {
        C.refs.push(new WeakRef(el));
        // prune dead refs here too, so the list can't grow without the launcher sampling it
        if (C.refs.length >= C.next) { C.refs = C.refs.filter(r => r.deref()); C.next = 2 * C.refs.length + 1024; }
      }
      return el;
    };
  }

  // 5. Crash watch: count WebGL context losses (a GPU/driver reset). Lime recreates the context
  //    on restore, but the GL cache and the sprite batcher hold state from the old one, so the
  //    launcher answers a loss with a reload instead (self.__perfGL.lost > 0).
  if (!self.__perfGL) {
    const G = self.__perfGL = { lost: 0, restored: 0, lastLost: 0 };
    const cv = w.__backend && w.__backend.canvas;
    if (cv) {
      cv.addEventListener('webglcontextlost', () => { G.lost++; G.lastLost = Date.now(); }, false);
      cv.addEventListener('webglcontextrestored', () => { G.restored++; }, false);
    }
  }

  const win = eng.root.stage.window;
  self.__idleonPerf = { version: args.version, eng: eng, fps: args.fps, recycle: !!P.__perfRecycle,
                        renderer: win.context && win.context.type };
  return out.join('; ') + '; renderer=' + self.__idleonPerf.renderer;
})(this, __ARGS__)
