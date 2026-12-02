// Summoning: cache the per-unit speed lookups for one logic step.
//
// Every 10 ms step the summoning screen (ActorEvents_623._event_11) walks every unit and calls
// ActorEvents_579._customBlock_Summoning("UnitSpd", type) - and "EnemySpd" for every enemy.
// _customBlock_Summoning is one 52 KB chain of `if ("Key" == e) return ...`; UnitSpd sits ~70%
// down it, EnemySpd falls through all of it into _customBlock_Summoning2, and both call
// "EndlessModifierID" twice more (which recurses once). So each lookup is ~5 chain walks, for
// every unit, 100 times a second: ~11% of the main thread in a busy fight (2026-11-27 profile).
//
// SummUpgBonus is cached too (added 2026-12-01). Summoning a charge calls UnitHP, UnitDMG and
// UnitSpd for every unit it spawns (SummonUnitq), and UnitHP/UnitDMG are ~15 SummUpgBonus lookups
// each. A doubled upgrade's lookup also runs getbonus2(597), SummUpgBonus(78) and the stone
// trials. In a late fight (400-800 units) that was 8-16% of the main thread, the lag
// felt while summoning into a big blob. SummUpgBonus reads only upgrade levels, the Doubler list,
// talent 597 and stone trials, none of which change mid-fight. Its only write is the scratch
// DNSM.SumUpgMoltoz, which nothing outside it reads. UnitHP/UnitDMG themselves read live battle
// state (GenINFO[123/124/185]) and stay uncached.
//
// These keys are pure reads (unit table, the endless modifier for the current wave, opponent
// difficulty, upgrade bonuses), which only change between matches. Results are cached per (key, args) and the
// cache is dropped at every Engine.update step, so a value can be at most one 10 ms step old.
// Every 64th cache hit is recomputed and compared (S.mismatches) as a running self-check; one
// mismatch turns the cache off for the rest of the session.
//
// S.keys is the live key set, so a running install can be extended without a reload.
//
// Evaluated at an Engine.onUpdate breakpoint: `this` = the Stencyl engine, __CLASSES__ = the
// Haxe class registry. self.__perfSumm.on = false bypasses the cache; .uninstall() removes it.
(function (eng, A) {
  const m = A["scripts.ActorEvents_579"];
  if (!m || typeof m._customBlock_Summoning !== 'function') return 'summoning cache: script not found';
  if (self.__perfSumm) { self.__perfSumm.on = true; return 'summoning cache on'; }

  const KEYS = new Set(['UnitSpd', 'EnemySpd', 'EndlessModifierID', 'SummUpgBonus']);
  const S = {on: true, hits: 0, misses: 0, checks: 0, mismatches: 0, lastMismatch: null, step: 0, keys: KEYS};
  const P = Object.getPrototypeOf(eng), update = P.update;
  P.update = function (a, b, c) { S.step++; return update.call(this, a, b, c); };

  const f = m._customBlock_Summoning, cache = new Map();
  let cachedStep = -1;
  m._customBlock_Summoning = function (e, t, i) {
    if (!S.on || !KEYS.has(e)) return f.call(this, e, t, i);
    if (cachedStep !== S.step) { cache.clear(); cachedStep = S.step; }
    const k = e + '|' + t + '|' + i;
    let v = cache.get(k);
    if (v === undefined) { v = f.call(this, e, t, i); cache.set(k, v); S.misses++; return v; }
    if ((++S.hits & 63) === 0) {
      S.checks++;
      const fresh = f.call(this, e, t, i);
      if (fresh !== v && !(fresh !== fresh && v !== v)) {
        S.mismatches++; S.lastMismatch = [k, v, fresh];
        S.on = false;      // never serve a value the game wouldn't: back to the game's own lookups
        return fresh;
      }
    }
    return v;
  };

  S.uninstall = () => { m._customBlock_Summoning = f; P.update = update; delete self.__perfSumm; };
  self.__perfSumm = S;
  return 'summoning cache on';
})(this, __CLASSES__)
