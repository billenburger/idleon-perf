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
    const track = t => {
      if (!t || !t.actor) return;
      let l = t.actor.__perfTasks || (t.actor.__perfTasks = []);
      if (l.length >= 64) l = t.actor.__perfTasks = l.filter(x => !x.done);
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
        if (own) { for (const t of own) t.done = true; e.__perfTasks = []; }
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

  const win = eng.root.stage.window;
  self.__idleonPerf = { version: args.version, eng: eng, fps: args.fps, recycle: !!P.__perfRecycle,
                        renderer: win.context && win.context.type };
  return out.join('; ') + '; renderer=' + self.__idleonPerf.renderer;
})(this, __ARGS__)
