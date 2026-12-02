// Summoning: fast path for the battle's unit-vs-enemy hit check.
//
// The summoning screen runs its battle inside its draw handler (ActorEvents_623._event_13). Every
// third logic step it walks every ready unit against every enemy, in order, and the first enemy
// that is alive and within reach gets hit:
//     .01 < hp(enemy) && DistanceEqn(ux, uy, ex, ey) < ur + er
// with every value read through Script.asNumber off the behaviour's fields. At 348 units x 110
// enemies that was 47 ms per frame (2026-11-27 timing probe), and the fight fell to ~16 fps.
//
// This copies the handler's source with two small edits:
//   - when a hit-check pass starts, the enemies' x, y and reach are converted to numbers once
//     (nothing in the pass moves enemies or changes the list; the list length is re-checked);
//   - for each unit the first matching enemy is found from those numbers. DistanceEqn is
//     .9604339*max(|dx|,|dy|) + .397824735*min(...) >= its first term, so an enemy whose first
//     term already reaches ur + er is skipped without the call. Others take the game's own test
//     (live hp, the game's DistanceEqn) in the same order, so the same enemy is chosen. The game's
//     loop then starts at that enemy and runs its own code for the hit.
// Every 64th unit is also scanned the original way and compared (self.__perfHits.mismatches);
// one mismatch turns the fast path off for the rest of the session.
//
// Compiled at global scope by the launcher (see compiled_at_global): __RESOLVE__ evaluates a name
// in the game's module scope, from the paused Engine.onUpdate frame. The copy is compiled with
// new Function, taking the game's minified module names (classes, set once at load) as arguments,
// so it runs at full speed. In that frame `t` is a local, not the module's Easing: it is passed in
// by hand, after checking the copy only uses it for easing curves. Locals here are __-prefixed so
// they cannot collide with a name the copy uses. self.__perfHits.uninstall() restores the original.
(function (__eng, __A, __resolve) {
  if (self.__perfHits) return 'summoning hit check already on';
  const __C = __A["scripts.ActorEvents_623"], __Ease = __A["com.stencyl.utils.motion.Easing"];
  const __S = __A["com.stencyl.behavior.Script"], __K = __A["scripts.ActorEvents_124"];
  if (!__C || !__Ease || !__S || !__K || typeof __C.prototype._event_13 !== 'function')
    return 'summoning hit check: classes not found';
  const __dist = __K._customBlock_DistanceEqn;
  const __bound = /\.9604339\*Math\.max\(/.test(String(__dist));   // prefilter only if the formula still matches
  const __PASS = 'if(0>=c.asNumber(this._GenINFO[122])){';
  const __SCAN = 'this._DRI=_,_=0;for(var o=this._GenINFO[121].length;_<o;)';
  const __orig = __C.prototype._event_13, __src = String(__orig);
  if (__src.split(__PASS).length !== 2 || __src.split(__SCAN).length !== 2)
    return 'summoning hit check: handler changed, not patched';

  const __num = v => typeof v === 'number' ? v : __S.asNumber(v);
  const __st = {on: true, passes: 0, units: 0, checks: 0, mismatches: 0, lastMismatch: null,
             x: new Float64Array(256), y: new Float64Array(256), r: new Float64Array(256), n: -1};
  // the original scan: first enemy index that is alive and in reach, or E.length
  const __slow = (u, E) => {
    for (let j = 0; j < E.length; j++) {
      const d = E[j];
      if (.01 < __S.asNumber(d[1]) && __dist(__S.asNumber(u[5]), __S.asNumber(u[6]), __S.asNumber(d[5]),
          __S.asNumber(d[6])) < __S.asNumber(u[7]) + __S.asNumber(d[7])) return j;
    }
    return E.length;
  };
  __st.pass = function (E) {
    __st.n = -1;
    if (!__st.on) return;
    const n = E.length;
    if (__st.x.length < n) { __st.x = new Float64Array(2 * n); __st.y = new Float64Array(2 * n); __st.r = new Float64Array(2 * n); }
    for (let j = 0; j < n; j++) { const d = E[j]; __st.x[j] = __num(d[5]); __st.y[j] = __num(d[6]); __st.r[j] = __num(d[7]); }
    __st.n = n; __st.passes++;
  };
  __st.first = function (self_, u, E) {
    const n = E.length;
    if (n !== __st.n) return 0;                       // off, or the list changed: the game scans from 0
    __st.units++;
    const ux = __num(u[5]), uy = __num(u[6]), ur = __num(u[7]), X = __st.x, Y = __st.y, R = __st.r;
    let found = n;
    for (let j = 0; j < n; j++) {
      const reach = ur + R[j], ex = X[j], ey = Y[j];
      if (__bound && .9604339 * Math.max(Math.abs(ux - ex), Math.abs(uy - ey)) >= reach) continue;
      if (.01 < __num(E[j][1]) && __dist(ux, uy, ex, ey) < reach) { found = j; break; }
    }
    if ((__st.units & 63) === 0) {
      __st.checks++;
      const want = __slow(u, E);
      if (want !== found) { __st.mismatches++; __st.lastMismatch = [want, found, n]; __st.on = false; return 0; }
    }
    if (found === n && n > 0) self_._DL2 = E[n - 1];   // what the full scan leaves behind
    return found;
  };

  const __patched = __src.replace(__PASS, __PASS + '__H.pass(this._GenINFO[121]);')
                         .replace(__SCAN, 'this._DRI=_,_=__H.first(this,this._DL1,this._GenINFO[121]);for(var o=this._GenINFO[121].length;_<o;)');
  // the copy's free names: identifiers outside strings and not after a `.`
  const __RESERVED = new Set(('break case catch class const continue debugger default delete do else export extends ' +
    'finally for function if import in instanceof new return super switch this throw try typeof var void while ' +
    'with yield let static enum await implements package protected interface private public null true false ' +
    'undefined NaN Infinity arguments eval').split(' '));
  const __code = __patched.replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'/g, '""');
  const __names = [...new Set(Array.from(__code.matchAll(/(?<![\w$.])[A-Za-z_$][\w$]*/g), m => m[0]))]
    .filter(n => !__RESERVED.has(n) && !n.startsWith('__'));
  for (const m of __code.matchAll(/(?<![\w$.])t\.(\w+)/g))
    if (__Ease[m[1]] == null) return 'summoning hit check: handler uses t.' + m[1] + ', not patched';
  let __fn;
  try {
    const __vals = __resolve('[' + __names.map(n => 'typeof ' + n + "==='undefined'?void 0:" + n).join(',') + ']');
    const __ti = __names.indexOf('t'); if (__ti >= 0) __vals[__ti] = __Ease;
    __fn = new Function(...__names, '__H', 'return ' + __patched).apply(null, __vals.concat([__st]));
  } catch (err) { return 'summoning hit check: ' + err + ', not patched'; }
  __C.prototype._event_13 = __fn;

  // actors already on screen bound the old handler at init: swap it in their draw listeners
  const __swapped = [];
  for (const __it = __eng.allActors.iterator(); __it.hasNext();) {
    const __x = __it.next(), __b = __x && __x.behaviors && __x.behaviors.getBehavior("ActorEvents_623");
    if (!__b || !__b.hx__closures__ || __orig.__id__ == null) continue;
    const __old = __b.hx__closures__[__orig.__id__], __list = __x.whenDrawing && __x.whenDrawing.listeners;
    const __i = __list ? __list.indexOf(__old) : -1;
    if (__i < 0) continue;
    const __new = __fn.bind(__b);
    __list[__i] = __new; __swapped.push([__list, __old, __new]);
  }
  __st.uninstall = () => {
    __C.prototype._event_13 = __orig;
    for (const [__list, __old, __new] of __swapped) { const __i = __list.indexOf(__new); if (__i >= 0) __list[__i] = __old; }
    delete self.__perfHits;
  };
  self.__perfHits = __st;
  return 'summoning hit check on' + (__swapped.length ? ' (' + __swapped.length + ' live)' : '') + (__bound ? '' : ', no prefilter');
})(this, __CLASSES__, __RESOLVE__)
