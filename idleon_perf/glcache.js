// WebGL redundant-state filter for OpenFL's GL renderer. Injected by idleon_perf/launcher.py --webgl.
// Evaluated with __GL__ = the WebGL context. Returns a status string.
//
// OpenFL 9 re-sends every shader parameter for every sprite. Measured on a busy map (58k sprite
// draws/s): enable/disableVertexAttribArray, vertexAttrib4f, activeTexture and uniform1i were
// 100% no-ops, bindTexture 51%. Each skipped call saves a trip through Chromium's WebGL binding.
//
// Only state with exact WebGL semantics is cached, and every cache is dropped whenever something
// could change that state behind it:
//   - attribute enable flags live in the bound VAO      -> reset on bindVertexArray(OES)
//   - generic attribute values are context-global       -> per index; other vertexAttrib* forms reset it
//   - texture bindings are per unit+target               -> reset on deleteTexture
//   - uniform values belong to a program link            -> keyed by location object; reset on linkProgram/deleteProgram
//   - everything                                          -> reset on context loss
(function (gl) {
  if (gl.__perfCache) { gl.__perfCache.enabled = true; return "gl cache re-enabled"; }
  const st = { enabled: true, program: undefined, unit: undefined, attribOn: new Map(), attribVal: new Map(),
               tex: new Map(), uni: new WeakMap(), skipped: 0, passed: 0 };
  const reset = () => { st.program = undefined; st.unit = undefined; st.attribOn.clear(); st.attribVal.clear();
                        st.tex.clear(); st.uni = new WeakMap(); };
  const o = {};
  const keep = n => (o[n] = gl[n].bind(gl));
  ["useProgram", "enableVertexAttribArray", "disableVertexAttribArray", "vertexAttrib4f",
   "activeTexture", "bindTexture", "uniform1i", "uniform1f", "uniform2f", "uniform3f", "uniform4f",
   "uniform2i", "uniform3i", "uniform4i", "bindVertexArray", "deleteTexture", "deleteProgram",
   "linkProgram", "vertexAttrib1f", "vertexAttrib2f", "vertexAttrib3f", "vertexAttrib1fv",
   "vertexAttrib2fv", "vertexAttrib3fv", "vertexAttrib4fv"].forEach(n => { if (gl[n]) keep(n); });

  const skip = () => { st.skipped++; };
  gl.useProgram = function (p) {
    if (st.enabled && p === st.program) return skip();
    st.passed++; st.program = p; return o.useProgram(p);
  };
  gl.enableVertexAttribArray = function (i) {
    if (st.enabled && st.attribOn.get(i) === true) return skip();
    st.passed++; st.attribOn.set(i, true); return o.enableVertexAttribArray(i);
  };
  gl.disableVertexAttribArray = function (i) {
    if (st.enabled && st.attribOn.get(i) === false) return skip();
    st.passed++; st.attribOn.set(i, false); return o.disableVertexAttribArray(i);
  };
  gl.vertexAttrib4f = function (i, x, y, z, w) {
    const v = st.attribVal.get(i);
    if (st.enabled && v && v[0] === x && v[1] === y && v[2] === z && v[3] === w) return skip();
    st.passed++; st.attribVal.set(i, [x, y, z, w]); return o.vertexAttrib4f(i, x, y, z, w);
  };
  for (const n of ["vertexAttrib1f", "vertexAttrib2f", "vertexAttrib3f", "vertexAttrib1fv",
                   "vertexAttrib2fv", "vertexAttrib3fv", "vertexAttrib4fv"]) {
    if (!o[n]) continue;
    gl[n] = function (i, ...a) { st.attribVal.delete(i); return o[n](i, ...a); };
  }
  gl.activeTexture = function (u) {
    if (st.enabled && u === st.unit) return skip();
    st.passed++; st.unit = u; return o.activeTexture(u);
  };
  gl.bindTexture = function (target, t) {
    const k = st.unit + ":" + target;
    if (st.enabled && st.unit !== undefined && st.tex.has(k) && st.tex.get(k) === t) return skip();
    st.passed++;
    if (st.unit === undefined) st.tex.clear(); else st.tex.set(k, t);
    return o.bindTexture(target, t);
  };
  const uniScalar = (n, arity) => {
    if (!o[n]) return;
    gl[n] = function (loc, a, b, c, d) {
      if (loc == null) return o[n](loc, a, b, c, d);
      const v = st.uni.get(loc);
      if (st.enabled && v && v[0] === a && (arity < 2 || v[1] === b) && (arity < 3 || v[2] === c) && (arity < 4 || v[3] === d))
        return skip();
      st.passed++; st.uni.set(loc, [a, b, c, d]);
      return arity === 1 ? o[n](loc, a) : arity === 2 ? o[n](loc, a, b) : arity === 3 ? o[n](loc, a, b, c) : o[n](loc, a, b, c, d);
    };
  };
  uniScalar("uniform1i", 1); uniScalar("uniform1f", 1); uniScalar("uniform2f", 2); uniScalar("uniform2i", 2);
  uniScalar("uniform3f", 3); uniScalar("uniform3i", 3); uniScalar("uniform4f", 4); uniScalar("uniform4i", 4);

  if (o.bindVertexArray) gl.bindVertexArray = function (v) { st.attribOn.clear(); return o.bindVertexArray(v); };
  const oes = gl.getExtension("OES_vertex_array_object");
  if (oes && oes.bindVertexArrayOES) {
    const ob = oes.bindVertexArrayOES.bind(oes);
    oes.bindVertexArrayOES = function (v) { st.attribOn.clear(); return ob(v); };
  }
  gl.deleteTexture = function (t) { st.tex.clear(); return o.deleteTexture(t); };
  gl.deleteProgram = function (p) { if (p === st.program) st.program = undefined; st.uni = new WeakMap(); return o.deleteProgram(p); };
  gl.linkProgram = function (p) { st.uni = new WeakMap(); return o.linkProgram(p); };
  gl.canvas.addEventListener("webglcontextlost", reset);
  gl.canvas.addEventListener("webglcontextrestored", reset);

  st.disable = () => { st.enabled = false; reset(); };
  gl.__perfCache = st;
  return "gl cache on";
})(__GL__)
