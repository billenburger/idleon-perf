// Alchemy: one inventory recount per pour tick instead of one per unit poured.
//
// Holding DECANT (pouring a cauldron's liquid into its Rate, Cap, ... upgrades) runs
// ActorEvents_232._event_liquidboosthold every 20 ms of game time, and the pour speeds up for as
// long as the button is held, with no ceiling: once it is going, tick n pours ceil(n/15)+2 units,
// so about 30 s in it is ~3,000 units a second. Each unit is one call to _customEvent_decant, and
// each of those ends with the "z" branch of _customEvent_PostOfficeIMG: a full recount of
// everything owned (inventory, every storage chest, liquids, meals, spices, ...) into two maps.
// That recount was 85% of the pour's cost (0.41 of 0.48 ms per unit, profiled 2026-12-07), and
// after ~15 s of holding the main thread was saturated (~98%, 15-20 fps). Identical with
// idleon-perf's other patches off and in the unpatched game: this is the game's own cost.
//
// The recount only reads game state and rebuilds the two maps, and nothing in a pour tick reads
// the maps between units. So inside a pour tick the "z" recounts are skipped and one runs when
// the tick returns: the maps and the CountInventory it triggers end the tick as the game leaves
// them. If anything does read the maps mid-tick, a getter runs the pending recount first, so it
// sees what the game would have shown. Any other PostOfficeIMG call mid-tick also runs the
// pending recount first, keeping the game's order. The liquid poured, the levels and every
// other effect of the pour are the game's own code.
//
// The tick is the TimedTask the behaviour registers in init: runPeriodically(20, w(this,
// this._event_liquidboosthold)), where w binds the method once and caches it on the instance. So
// the handler is patched on the prototype, and every instance created from now on (a map
// change, or the whole session when idleon-perf patches at the title screen) binds the patched
// one itself. Instances that already exist hold the game's bound handler in their task; the
// task is found by that function and swapped. (The first version looked for the task the first
// time an instance recounted, but init recounts long before it registers the task: every
// instance created after the patch went unpatched.)
// Self-check: every 64th coalesced recount is run a second time and the maps compared. A
// difference means the recount isn't a pure function of the game state, and the patch turns
// itself off (self.__perfPour.mismatches). .on = false passes everything through;
// .uninstall() restores the game's code.
(function (__eng, __A) {
  if (self.__perfPour) return 'alchemy pour already on';
  const C = __A["scripts.ActorEvents_232"], P = C && C.prototype;
  if (!P || typeof P._event_liquidboosthold !== 'function' || typeof P._customEvent_decant !== 'function'
      || typeof P._customEvent_PostOfficeIMG !== 'function')
    return 'alchemy pour: class not found';
  const hold = P._event_liquidboosthold, recount = P._customEvent_PostOfficeIMG;
  if (!/this\._customEvent_decant\(\)/.test(String(hold))
      || !/this\._TRIGGERtext="z",this\._customEvent_PostOfficeIMG\(\)/.test(String(P._customEvent_decant))
      || !/indexOf\("z"\)\)\{for\([^;]*shout\("_customEvent_CountInventory"\),this\._ItemsAndStorageOWNED=new [\w$]+,this\._JustStorageOWNED=new [\w$]+,/.test(String(recount)))
    return 'alchemy pour: game code changed, not patched';

  const MAPS = ['_ItemsAndStorageOWNED', '_JustStorageOWNED'];
  const S = {on: true, ticks: 0, deferred: 0, recounts: 0, earlyReads: 0, checks: 0, mismatches: 0,
             lastMismatch: null, instances: 0, cur: null, pending: null};
  const wrapped = [];    // [task, the game's bound handler, our wrapper]
  const seen = [];       // instances that have had a marked tick (their maps have getters)
  const snap = inst => MAPS.map(k => {
    const h = inst[k] && inst[k].h;
    return h ? JSON.stringify(Object.keys(h).sort().map(x => [x, h[x]])) : String(inst[k]);
  }).join('|');

  // run the recount the tick skipped, on the instance it was skipped for
  const flush = () => {
    const inst = S.pending;
    if (!inst) return;
    S.pending = null;
    const was = inst._TRIGGERtext;
    inst._TRIGGERtext = 'z';
    try {
      recount.call(inst);
      S.recounts++;
      if ((S.recounts & 63) === 0) {
        S.checks++;
        const a = snap(inst);
        recount.call(inst);
        const b = snap(inst);
        if (a !== b) { S.mismatches++; S.lastMismatch = [a.length, b.length]; S.on = false; }
      }
    } finally { inst._TRIGGERtext = was; }
  };

  // an instance's first marked tick: getters on its maps, so a read mid-tick runs the pending
  // recount first and sees what the game would have shown
  const adopt = inst => {
    inst.__perfPourSeen = true;
    seen.push(inst);
    S.instances++;
    for (const k of MAPS) {
      let v = inst[k];
      Object.defineProperty(inst, k, {configurable: true, enumerable: true,
        get() { if (S.pending === inst) { S.earlyReads++; flush(); } return v; },
        set(x) { v = x; }});
    }
  };

  // one pour tick: its "z" recounts wait, and one runs when the tick returns
  const tick = (inst, fn, task) => {
    if (!S.on || S.cur) return fn.call(inst, task);
    if (!inst.__perfPourSeen) adopt(inst);
    S.cur = inst; S.ticks++;
    try { return fn.call(inst, task); } finally { S.cur = null; flush(); }
  };

  // instances created from now on bind this one in init
  const held = function (task) { return tick(this, hold, task); };
  P._event_liquidboosthold = held;

  // instances that already exist: swap the game's bound handler in their task
  const wrapTask = inst => {
    const bound = hold.__id__ != null && inst.hx__closures__ && inst.hx__closures__[hold.__id__];
    if (!bound) return false;
    const T = __eng.tasks;
    for (let i = T.length - 1; i >= 0; i--) {
      const t = T[i];
      if (!t || t.toExecute !== bound) continue;
      const w = function (task) { return tick(inst, bound, task); };
      t.toExecute = w;
      wrapped.push([t, bound, w]);
      return true;
    }
    return false;
  };

  P._customEvent_PostOfficeIMG = function () {
    if (S.cur === this && S.on) {
      if (this._TRIGGERtext === 'z') { S.pending = this; S.deferred++; return; }
      flush();
    }
    return recount.apply(this, arguments);
  };

  let live = 0;
  for (const it = __eng.allActors.iterator(); it.hasNext();) {
    const x = it.next(), b = x && x.behaviors && x.behaviors.getBehavior("ActorEvents_232");
    if (b && wrapTask(b)) live++;
  }

  S.uninstall = () => {
    flush();
    S.on = false;     // instances that bound the patched handler keep it; it passes straight through
    P._event_liquidboosthold = hold;
    P._customEvent_PostOfficeIMG = recount;
    for (const [t, bound, w] of wrapped) if (t.toExecute === w) t.toExecute = bound;
    for (const inst of seen) {
      for (const k of MAPS) {
        const v = inst[k];
        Object.defineProperty(inst, k, {value: v, writable: true, configurable: true, enumerable: true});
      }
      delete inst.__perfPourSeen;
    }
    delete self.__perfPour;
  };
  self.__perfPour = S;
  return 'alchemy pour on' + (live ? ' (' + live + ' live)' : '');
})(this, __CLASSES__)
