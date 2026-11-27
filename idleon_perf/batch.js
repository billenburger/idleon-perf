// Sprite batching for OpenFL's WebGL renderer (idleon-perf --webgl).
//
// OpenFL 9 draws every Bitmap with its own draw call and re-sends all shader state for it, and
// in Idleon nearly every sprite has its own texture (333 textures for 353 sprites in one frame).
// So this batches across textures: Context3DBitmap.render queues a quad (transformed to clip
// space on the CPU) and up to 16 textures are bound per draw, the fragment shader picking one per
// quad. Only plain sprites are queued (default shader, no mask, no scrollRect); everything else
// takes OpenFL's own path.
//
// Ordering: every Context3D call that sets state, draws, clears or presents flushes the queue
// first (wrapped below), so the queue always draws with the state it was built under and before
// anything that follows it. The flush draws through raw GL but keeps Context3D's mirror of GL
// state (__contextState) truthful: it applies the pending framebuffer/viewport/blend/scissor/
// stencil state with Context3D's own __flushGL* methods, binds buffers through __bindGL*, and
// disables the current OpenFL shader the way __flushGLProgram would, so OpenFL re-enables it
// before its next draw. The fragment shader is OpenFL's DisplayObjectShader with a per-quad
// colour transform.
//
// Evaluated at an Engine.onUpdate breakpoint: `this` = the Stencyl engine, __CLASSES__ = the Haxe
// class registry, __ATLAS__ = whether the texture atlas starts on (idleon-perf --atlas).
// ctx.__perfBatch.on = false falls back to OpenFL's path; .atlasOn toggles the atlas;
// .uninstall() removes everything.
(function (eng, A) {
  const ctx = eng.root.stage.context3D;
  if (!ctx) return 'canvas renderer: no batching';
  const qg = A["openfl.display._internal.Context3DBitmap"];
  const Lc = A["openfl.display3D.Context3D"];
  const Nh = A["openfl.display._internal.SamplerState"];
  const PP = A["com.stencyl.graphics.shaders.PostProcess"];
  if (!qg || !Lc || !Nh) return 'batching: OpenFL classes not found';
  if (ctx.__perfBatch) {
    ctx.__perfBatch.on = true;
    return 'sprite batching on (' + ctx.__perfBatch.units + ' textures/draw)';
  }

  const gl = ctx.gl;
  const UNITS = Math.min(16, gl.getParameter(gl.MAX_TEXTURE_IMAGE_UNITS));
  const MAXQ = 2048;                  // quads per draw; Context3D's quad index buffer holds 16383
  const FPV = 16;                     // floats/vertex: pos.xy uv | tex alpha hasCT z | mult | offset
  const data = new Float32Array(MAXQ * 4 * FPV);
  const SMOOTH = new Nh(0, 4, 2), NEAREST = new Nh(0, 5, 2);   // what applyBitmapData asks for

  let pick = '';
  for (let k = 0; k < UNITS; k++)
    pick += (k ? ' else ' : '') + (k < UNITS - 1 ? 'if (vInfo.x < ' + (k + 0.5) + ') ' : '') +
            'c = texture2D(uTex[' + k + '], vUV);';
  const VS = 'attribute vec4 aPos; attribute vec4 aInfo; attribute vec4 aMult; attribute vec4 aOff;\n' +
    'varying vec2 vUV; varying vec4 vInfo; varying vec4 vMult; varying vec4 vOff;\n' +
    'void main(void) { vUV = aPos.zw; vInfo = aInfo; vMult = aMult; vOff = aOff / 255.0;\n' +
    '  gl_Position = vec4(aPos.xy, aInfo.w, 1.0); }';
  const FS = 'precision highp float;\n' +
    'uniform sampler2D uTex[' + UNITS + '];\n' +
    'varying vec2 vUV; varying vec4 vInfo; varying vec4 vMult; varying vec4 vOff;\n' +
    'void main(void) {\n  vec4 c;\n  ' + pick + '\n' +
    '  if (c.a == 0.0) { gl_FragColor = vec4(0.0); }\n' +
    '  else if (vInfo.z > 0.5) {\n' +
    '    c = vec4(c.rgb / c.a, c.a);\n' +
    '    c = clamp(vOff + vec4(c.rgb * vMult.xyz, c.a), 0.0, 1.0);\n' +
    '    gl_FragColor = c.a > 0.0 ? vec4(c.rgb * c.a * vInfo.y, c.a * vInfo.y) : vec4(0.0);\n' +
    '  } else { gl_FragColor = c * vInfo.y; }\n}';

  function shader(type, src) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }
  const prog = gl.createProgram();
  gl.attachShader(prog, shader(gl.VERTEX_SHADER, VS));
  gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FS));
  ['aPos', 'aInfo', 'aMult', 'aOff'].forEach((n, i) => gl.bindAttribLocation(prog, i, n));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  const uTex = gl.getUniformLocation(prog, 'uTex');
  const vbo = gl.createBuffer();

  const B = {
    on: true, units: UNITS, n: 0, texs: [], smooth: [], gen: 1, flushing: false, ready: false,
    draws: 0, quads: 0, error: null,
    atlasOn: __ATLAS__, atlasQuads: 0, copies: 0, recopies: 0, shared: 0, incomplete: 0, tooMany: 0, resets: 0, pages: 0, frame: 0,
    disable() { this.on = false; },
  };

  // ---- texture atlas ------------------------------------------------------------------------
  // Almost every sprite has its own texture, so even batched draws bind 16 textures each. Small
  // textures are copied (GPU to GPU, copyTexSubImage2D through a read framebuffer) into shared
  // pages with a 1-texel border duplicating their edges - what CLAMP_TO_EDGE gives the original
  // under bilinear filtering. A texture is recopied when it is re-uploaded (upload methods bump
  // __pbStamp); render targets and textures that keep changing are never atlased. When the
  // pages fill up, everything is dropped and rebuilt (after flushing the queue).
  const PAGE = 2048, MAXPAGES = 6, MAXSPRITE = 256, MAXCOPIES = 4, MINFRAMES = 3;
  const pages = {true: [], false: []};
  let epoch = 1, resetTimes = [];
  const INST = Math.random();
  const fbo = gl.createFramebuffer();

  function newPage(smooth) {
    const tex = gl.createTexture();
    ctx.__bindGLTexture2D(tex);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, PAGE, PAGE);
    const f = smooth ? gl.LINEAR : gl.NEAREST;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, f);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, f);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    B.pages++;
    return {page: true, glTex: tex, smooth, shelves: [], top: 0};
  }
  function allocIn(p, w, h) {
    for (const s of p.shelves)
      if (h <= s.h && h * 4 >= s.h * 3 && s.x + w <= PAGE) { const x = s.x; s.x += w; return [x, s.y]; }
    if (p.top + h > PAGE || w > PAGE) return null;
    const s = {y: p.top, h, x: w}; p.shelves.push(s); p.top += h;
    return [0, s.y];
  }
  function alloc(smooth, w, h) {
    const list = pages[smooth];
    for (const p of list) { const r = allocIn(p, w, h); if (r) return [p, r[0], r[1]]; }
    if (pages.true.length + pages.false.length < MAXPAGES) {
      const p = newPage(smooth); list.push(p);
      const r = allocIn(p, w, h); return [p, r[0], r[1]];
    }
    // full: drop everything (queued quads may point into the pages, so draw them first)
    flush();
    for (const p of pages.true.concat(pages.false)) { p.shelves = []; p.top = 0; }
    epoch++; B.resets++;
    const now = performance.now();
    resetTimes = resetTimes.filter(t => now - t < 10000); resetTimes.push(now);
    if (resetTimes.length > 3) { B.atlasOn = false; return null; }   // working set doesn't fit
    if (!list.length) return null;
    const r = allocIn(list[0], w, h);
    return r ? [list[0], r[0], r[1]] : null;
  }
  // Stencyl gives every actor its own BitmapData (and so its own texture) over a shared lime
  // Image - 396 textures over 10 images in one scene - so copies are keyed by image + version.
  const byImage = {true: new WeakMap(), false: new WeakMap()};
  function adopt(tex, ent, stamp) {
    tex.__pbAPage = ent.page; tex.__pbAEpoch = epoch; tex.__pbAStamp = stamp; tex.__pbASmooth = ent.smooth;
    tex.__pbU0 = ent.u0; tex.__pbU1 = ent.u1; tex.__pbV0 = ent.v0; tex.__pbV1 = ent.v1;
    return true;
  }
  function atlased(tex, smooth, img) {
    const stamp = tex.__pbStamp | 0;
    if (tex.__pbAEpoch === epoch && tex.__pbAStamp === stamp && tex.__pbASmooth === smooth) return true;
    if (tex.__pbInst !== INST) {          // per-install bookkeeping (a reinstall starts clean)
      tex.__pbInst = INST; tex.__pbCopies = 0; tex.__pbNoAtlas = false; tex.__pbSeenStamp = -1;
    }
    if (tex.__pbNoAtlas || tex.__pbAlpha || tex.__pbRT || tex.__textureTarget !== gl.TEXTURE_2D) return false;
    // getTexture() just synced this texture to the image, so a copy of the same image version fits
    const ent = img != null ? byImage[smooth].get(img) : undefined;
    if (ent !== undefined && ent.epoch === epoch && ent.ver === img.version) { B.shared++; return adopt(tex, ent, stamp); }
    // only textures that have been drawn unchanged in a few frames: Idleon creates short-lived
    // textures all the time (damage numbers, popups) and copying those costs more than it saves
    if (tex.__pbSeenStamp !== stamp) { tex.__pbSeenStamp = stamp; tex.__pbSeen = 0; tex.__pbSeenFrame = -1; }
    if (tex.__pbSeenFrame !== B.frame) { tex.__pbSeenFrame = B.frame; tex.__pbSeen++; }
    if (tex.__pbSeen < MINFRAMES) return false;
    const w = tex.__pbW || tex.__width, h = tex.__pbH || tex.__height;
    if (!(w > 0 && h > 0 && w <= MAXSPRITE && h <= MAXSPRITE)) { tex.__pbNoAtlas = true; return false; }
    if (++tex.__pbCopies > MAXCOPIES) { tex.__pbNoAtlas = true; B.tooMany++; return false; }  // keeps changing
    const a = alloc(smooth, w + 2, h + 2);
    if (!a) return false;
    const [p, x, y] = a, src = tex.__getTexture();
    const prevRead = gl.getParameter(gl.READ_FRAMEBUFFER_BINDING);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.READ_FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, src, 0);
    // the status query can stall on the GPU: only ask for textures not uploaded from an RGBA image
    const ok = tex.__pbRGBA === true ||
               gl.checkFramebufferStatus(gl.READ_FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
    if (ok) {
      ctx.__bindGLTexture2D(p.glTex);
      const c = (dx, dy, sx, sy, cw, ch) => gl.copyTexSubImage2D(gl.TEXTURE_2D, 0, x + dx, y + dy, sx, sy, cw, ch);
      c(1, 1, 0, 0, w, h);                                                  // the texture
      c(1, 0, 0, 0, w, 1); c(1, h + 1, 0, h - 1, w, 1);                      // top/bottom border
      c(0, 1, 0, 0, 1, h); c(w + 1, 1, w - 1, 0, 1, h);                      // left/right border
      c(0, 0, 0, 0, 1, 1); c(w + 1, 0, w - 1, 0, 1, 1);                      // corners
      c(0, h + 1, 0, h - 1, 1, 1); c(w + 1, h + 1, w - 1, h - 1, 1, 1);
    }
    gl.framebufferTexture2D(gl.READ_FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, null, 0);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, prevRead);
    if (!ok) { tex.__pbNoAtlas = true; B.incomplete++; return false; }      // e.g. ALPHA textures
    B.copies++; if (tex.__pbCopies > 1) B.recopies++;
    const e = {page: p, epoch, smooth, ver: img != null ? img.version : -1,
               u0: (x + 1) / PAGE, u1: (x + 1 + w) / PAGE, v0: (y + 1) / PAGE, v1: (y + 1 + h) / PAGE};
    if (img != null && tex.__pbRGBA === true) byImage[smooth].set(img, e);
    return adopt(tex, e, stamp);
  }

  function flush() {
    if (B.n === 0 || B.flushing) return;
    B.flushing = true;
    try {
      const st = ctx.__state, cs = ctx.__contextState, stage = ctx.__stage;
      // what Context3D.drawTriangles does before every draw
      if (st.renderToTexture == null) {
        if (stage.context3D != ctx || stage.__renderer.__cleared) { if (!ctx.__cleared) ctx.clear(0, 0, 0, 0, 1, 0, 1); }
        else stage.__renderer.__clear();
      }
      ctx.__flushGLFramebuffer(); ctx.__flushGLViewport(); ctx.__flushGLBlend();
      if (cs.colorMaskRed != st.colorMaskRed || cs.colorMaskGreen != st.colorMaskGreen ||
          cs.colorMaskBlue != st.colorMaskBlue || cs.colorMaskAlpha != st.colorMaskAlpha) {
        gl.colorMask(st.colorMaskRed, st.colorMaskGreen, st.colorMaskBlue, st.colorMaskAlpha);
        cs.colorMaskRed = st.colorMaskRed; cs.colorMaskGreen = st.colorMaskGreen;
        cs.colorMaskBlue = st.colorMaskBlue; cs.colorMaskAlpha = st.colorMaskAlpha;
      }
      ctx.__flushGLCulling(); ctx.__flushGLDepth(); ctx.__flushGLScissor(); ctx.__flushGLStencil();
      // take the program over the way __flushGLProgram switches shaders
      if (cs.shader != null) { cs.shader.__disable(); cs.shader = null; }
      if (cs.program != null) { cs.program.__disable(); cs.program = null; }
      gl.useProgram(prog);
      if (!B.ready) {
        gl.uniform1iv(uTex, Int32Array.from({length: UNITS}, (_, i) => i));
        B.ready = true;
      }
      ctx.__bindGLArrayBuffer(vbo);
      gl.bufferData(gl.ARRAY_BUFFER, data.subarray(0, B.n * 4 * FPV), gl.STREAM_DRAW);
      for (let a = 0; a < 4; a++) {
        gl.enableVertexAttribArray(a);
        gl.vertexAttribPointer(a, 4, gl.FLOAT, false, FPV * 4, a * 16);
      }
      for (let k = 0; k < B.texs.length; k++) {
        gl.activeTexture(gl.TEXTURE0 + k);
        const t = B.texs[k];
        if (t.page === true) { ctx.__bindGLTexture2D(t.glTex); continue; }
        ctx.__bindGLTexture2D(t.__getTexture());
        t.__setSamplerState(B.smooth[k] ? SMOOTH : NEAREST);
      }
      gl.activeTexture(gl.TEXTURE0);
      ctx.__bindGLElementArrayBuffer(ctx.__quadIndexBuffer.__id);
      gl.drawElements(gl.TRIANGLES, B.n * 6, gl.UNSIGNED_SHORT, 0);
      for (let a = 0; a < 4; a++) gl.disableVertexAttribArray(a);
      B.draws++; B.quads += B.n;
    } finally {
      B.n = 0; B.texs.length = 0; B.smooth.length = 0; B.gen++; B.flushing = false;
    }
  }
  B.flush = flush;

  // Flush-first wrappers on every Context3D entry point that changes state, draws, clears or
  // presents. Not the __flushGL* pieces that only __flushGL itself (or our flush) calls: these
  // wrappers run thousands of times a frame, so they take fixed parameters (no `arguments`).
  const FLUSH_BEFORE = /^(set|clear|draw|present|configureBackBuffer|dispose|__drawTriangles|__renderStage3D|__setGLBlendEquation|__flushGL$|__flushGLProgram$|__flushGLTextures$)/;
  const originals = [];
  const wrap = (obj, name) => {
    const f = obj[name];
    originals.push([obj, name, f]);
    obj[name] = function (a, b, c, d, e, g, h) {
      if (B.n !== 0 && !B.flushing) flush();
      return f.call(this, a, b, c, d, e, g, h);
    };
  };
  const P = Lc.prototype;
  for (const name of Object.keys(P))
    if (typeof P[name] === 'function' && FLUSH_BEFORE.test(name)) wrap(P, name);
  const present = P.present;                               // frame counter for the atlas
  P.present = function (a, b, c, d, e, g, h) { B.frame++; return present.call(this, a, b, c, d, e, g, h); };
  originals.push([P, 'present', present]);
  // render targets change on the GPU behind any upload tracking: never atlas them
  const setRT = P.setRenderToTexture;
  P.setRenderToTexture = function (a, b, c, d, e, g, h) {
    if (a != null) a.__pbRT = true;
    return setRT.call(this, a, b, c, d, e, g, h);
  };
  originals.push([P, 'setRenderToTexture', setRT]);
  // uploads: bump the texture's stamp so its atlas copy is redone; draw queued quads that sample
  // it first. __uploadFromImage sizes the texture to the image buffer, not the BitmapData.
  for (const cls of ['TextureBase', 'RectangleTexture', 'Texture']) {
    const C = A['openfl.display3D.textures.' + cls];
    if (!C) continue;
    for (const name of Object.keys(C.prototype)) {
      const f = C.prototype[name];
      if (typeof f !== 'function' || !/upload/i.test(name)) continue;
      originals.push([C.prototype, name, f]);
      C.prototype[name] = function (a, b, c, d, e, g, h) {
        if (B.n !== 0 && this.__pbGen === B.gen && !B.flushing) flush();
        this.__pbStamp = (this.__pbStamp | 0) + 1;
        if (name === '__uploadFromImage' && a && a.buffer) {
          this.__pbW = a.buffer.width; this.__pbH = a.buffer.height;
          this.__pbRGBA = a.buffer.bitsPerPixel !== 1;             // 1 = ALPHA: not copyable
          this.__pbAlpha = !this.__pbRGBA;
        } else this.__pbRGBA = false;
        return f.call(this, a, b, c, d, e, g, h);
      };
    }
  }
  // Stencyl post-process shaders draw with raw GL
  if (PP) for (const name of Object.keys(PP.prototype))
    if (typeof PP.prototype[name] === 'function' && name !== 'constructor') wrap(PP.prototype, name);
  B.uninstall = () => {
    flush();
    for (const [obj, name, f] of originals.slice().reverse()) obj[name] = f;   // some are wrapped twice
    qg.render = orig; delete qg.__perfOrig; delete ctx.__perfBatch;
    for (const p of pages.true.concat(pages.false)) gl.deleteTexture(p.glTex);
    gl.deleteFramebuffer(fbo); gl.deleteBuffer(vbo); gl.deleteProgram(prog);
  };

  const orig = qg.render, mult = [1, 1, 1, 1], off = [0, 0, 0, 0];
  qg.__perfOrig = orig;
  qg.render = function (e, t) {
    const b = t.__context3D.__perfBatch;
    if (b === undefined || !b.on || e.__worldShader != null || e.__mask != null || e.__scrollRect != null)
      return orig.call(this, e, t);
    const bd = e.__bitmapData;
    if (!e.__renderable || 0 >= e.__worldAlpha || bd == null || !bd.__isValid) return;
    try {
      t.__setBlendMode(e.__worldBlendMode);                 // flushes if the blend factors change
      const tex = bd.getTexture(t.__context3D);
      if (tex == null) return orig.call(this, e, t);
      const m = t.__getMatrix(e.__renderTransform, e.pixelSnapping);
      if (m[2] !== 0 || m[3] !== 0 || m[6] !== 0 || m[7] !== 0 || m[15] !== 1) return orig.call(this, e, t);
      if (b.n >= MAXQ) b.flush();
      const smooth = !!(t.__allowSmoothing && (e.smoothing || t.__upscaled));
      let src = tex, u0 = 0, v0 = 0, u1 = 1, v1 = 1;
      if (b.atlasOn && atlased(tex, smooth, bd.image)) {
        src = tex.__pbAPage; u0 = tex.__pbU0; u1 = tex.__pbU1; v0 = tex.__pbV0; v1 = tex.__pbV1;
        b.atlasQuads++;
      }
      let slot = src.__pbGen === b.gen ? src.__pbSlot : -1;
      if (slot >= 0 && b.smooth[slot] !== smooth) { b.flush(); slot = -1; }
      if (slot < 0) {
        if (b.texs.length >= UNITS) b.flush();
        slot = b.texs.length; b.texs.push(src); b.smooth.push(smooth);
        src.__pbGen = b.gen; src.__pbSlot = slot;
      }
      const ct = e.__worldColorTransform, hasCT = ct != null && !ct.__isDefault(true);
      if (hasCT) ct.__setArrays(mult, off);
      const alpha = e.__worldAlpha * t.__worldAlpha, w = bd.width, h = bd.height;
      const m0 = m[0], m1 = m[1], m4 = m[4], m5 = m[5], m12 = m[12], m13 = m[13], z = m[14];
      // OpenFL's BitmapData vertex order: (w,h) (0,h) (w,0) (0,0); quad indices 0 1 2 2 1 3
      let o = b.n * 4 * FPV;
      for (let v = 0; v < 4; v++) {
        const x = (v & 1) ? 0 : w, y = (v & 2) ? 0 : h;
        data[o] = m0 * x + m4 * y + m12; data[o + 1] = m1 * x + m5 * y + m13;
        data[o + 2] = x === 0 ? u0 : u1; data[o + 3] = y === 0 ? v0 : v1;
        data[o + 4] = slot; data[o + 5] = alpha; data[o + 6] = hasCT ? 1 : 0; data[o + 7] = z;
        if (hasCT) {
          data[o + 8] = mult[0]; data[o + 9] = mult[1]; data[o + 10] = mult[2]; data[o + 11] = 1;
          data[o + 12] = off[0]; data[o + 13] = off[1]; data[o + 14] = off[2]; data[o + 15] = off[3];
        }
        o += FPV;
      }
      b.n++;
    } catch (err) {
      b.error = String(err && err.stack || err);
      b.on = false;
      b.n = 0; b.texs.length = 0; b.smooth.length = 0; b.gen++;
      return orig.call(this, e, t);
    }
  };

  ctx.__perfBatch = B;
  return 'sprite batching on (' + UNITS + ' textures/draw)';
})(this, __CLASSES__)
