// Image sweep: remove images the game attached to an actor and then lost track of.
//
// Found 2026-11-27 in spelunking (ActorEvents_713): each new cave layer builds its floor tiles
// into _UIinventory16[17], and finishing a layer only fades the old tiles to alpha 0
// (_customEvent_SpelunkStuff) before the next layer overwrites the array slots. The old tiles
// stay attached to the spelunking actor for good: ~144 per layer, 7,800 after a few minutes of
// play and ~100k an hour when layers go fast. Each costs ~2-3 KB of JS heap, and every frame
// the display list walks all of them - the game slows down the longer you spelunk, and a long
// session heads for the ~3.5 GB JS heap cap (a white screen).
//
// An attached image is an orphan when no script can reach it any more (no field, array or map
// of any actor's or the scene's behaviours holds it), it is fully transparent, and both
// have held for 20 s. Nothing in the game can show or touch it again, so removing it changes
// nothing on screen. Removal is what Script.removeImage does: drop it from the actor's
// attachedImages and from its parent. Generic: any actor with 300+ attached images is checked
// every 10 s, at most 1,500 removals per pass so the backlog clears without a hitch.
//
// self.__perfSweep: {on, removed, runs, skipped, pending, last}; .on = false pauses it, .uninstall() stops it.
(function (eng) {
  if (self.__perfSweep) { self.__perfSweep.on = true; return 'image sweep on'; }
  const S = self.__perfSweep = { on: true, removed: 0, runs: 0, skipped: 0, pending: 0, last: 0, byType: {} };
  const MIN_IMAGES = 300, AGE_MS = 20000, PER_PASS = 1500, EVERY_MS = 10000, FULL_EVERY_MS = 60000;
  let lastSig = '', lastFull = -Infinity;
  const orphanSince = new WeakMap();
  const plain = o => { const p = Object.getPrototypeOf(o); return p === Object.prototype || p === null; };

  // every image in `attached` that some actor's scripts can still reach
  function reachable(attached) {
    const found = new Set(), seen = new Set(), stack = [];
    for (const it = eng.allActors.iterator(); it.hasNext();) {
      const a = it.next(), bs = a && a.behaviors && a.behaviors.behaviors;
      if (bs) for (const b of bs) if (b && b.script) stack.push(b.script, 0);
    }
    for (const b of (eng.behaviors && eng.behaviors.behaviors) || []) if (b && b.script) stack.push(b.script, 0);
    while (stack.length) {
      const depth = stack.pop(), o = stack.pop();
      if (seen.has(o)) continue;
      seen.add(o);
      if (attached.has(o)) { found.add(o); continue; }
      if (depth > 8) continue;
      if (Array.isArray(o)) {
        for (let i = 0; i < o.length; i++) { const v = o[i]; if (v && typeof v === 'object') stack.push(v, depth + 1); }
      } else if (depth === 0 || plain(o) || (o.h && typeof o.h === 'object')) {   // a script, {}, or a haxe map
        for (const k in o) {
          const v = o[k];
          if (v && typeof v === 'object' && k !== 'actor' && k !== 'wrapper' && k !== 'engine') stack.push(v, depth + 1);
        }
      }
    }
    return found;
  }

  function sweep() {
    if (!S.on) return;
    S.runs++;
    const now = performance.now();
    let budget = PER_PASS;
    const big = [];
    for (const it = eng.allActors.iterator(); it.hasNext();) {
      const a = it.next();
      if (a && a.attachedImages && a.attachedImages.length >= MIN_IMAGES) big.push(a);
    }
    if (!big.length) return;
    // The reference walk costs ~20-30 ms. Orphans appear when the game attaches new images, so
    // skip the pass while no big actor's image count changed and no orphan is waiting to age
    // out - but still walk at least once a minute.
    const sig = big.map(a => a.typeID + ':' + a.attachedImages.length).join(',');
    if (sig === lastSig && !S.pending && now - lastFull < FULL_EVERY_MS) { S.skipped++; return; }
    lastFull = now;
    let pending = 0;
    const all = new Set();
    for (const a of big) for (const im of a.attachedImages) all.add(im);
    const live = reachable(all);
    for (const a of big) {
      if (budget <= 0) break;
      const imgs = a.attachedImages;
      const dead = new Set();
      for (const im of imgs) {
        if (live.has(im) || im.__alpha !== 0) { orphanSince.delete(im); continue; }
        const t = orphanSince.get(im);
        if (t === undefined) { orphanSince.set(im, now); pending++; }
        else if (now - t >= AGE_MS && budget > 0) { dead.add(im); budget--; }
        else pending++;
      }
      if (!dead.size) continue;
      let j = 0;                                   // compact in place: others hold this array
      for (let i = 0; i < imgs.length; i++) if (!dead.has(imgs[i])) imgs[j++] = imgs[i];
      imgs.length = j;
      for (const im of dead) if (im.parent) im.parent.removeChild(im);
      S.removed += dead.size;
      S.byType[a.typeID] = (S.byType[a.typeID] || 0) + dead.size;
    }
    S.pending = pending;
    lastSig = big.map(a => a.typeID + ':' + a.attachedImages.length).join(',');
    S.last = performance.now() - now;
  }

  const timer = setInterval(() => { try { sweep(); } catch (err) { S.error = String(err); } }, EVERY_MS);
  S.uninstall = () => { clearInterval(timer); delete self.__perfSweep; };
  return 'image sweep on';
})(this)
