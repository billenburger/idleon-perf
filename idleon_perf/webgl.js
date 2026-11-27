// Injected by idleon_perf/launcher.py --webgl while paused in Lime's HTML5Window constructor (before the
// render context and the OpenFL Stage exist). __WIN__ is that constructor's argument (the lime
// Window), __CLASSES__ the minified name of Haxe's class registry ($hxClasses) in N.js.
//
// The game is built with OpenFL's `canvas` define, which compiles the OPENGL/WEBGL case out of
// Stage.__createRenderer — but OpenGLRenderer, Context3D and every Context3D* draw class are
// still in the bundle. Asking Lime for a WebGL context and restoring that case (verbatim from
// OpenFL 9) gives the GPU renderer. Without the restore the screen stays black: no renderer,
// and Stencyl's GLUtil.initialize throws on the missing stage.context3D.
(() => {
  const S = __CLASSES__["openfl.display.Stage"];
  const C3 = __CLASSES__["openfl.display3D.Context3D"];
  const GLR = __CLASSES__["openfl.display.OpenGLRenderer"];
  if (!S || !C3 || !GLR) throw new Error("OpenFL GL classes not found: " + [!!S, !!C3, !!GLR]);
  if (!S.prototype.__perfGL) {
    const orig = S.prototype.__createRenderer;
    S.prototype.__createRenderer = function () {
      const type = this.window.context.type;
      if (type !== "webgl" && type !== "opengl" && type !== "opengles") return orig.call(this);
      const w = this.window.__width * this.window.__scale | 0;
      const h = this.window.__height * this.window.__scale | 0;
      this.context3D = new C3(this);
      this.context3D.configureBackBuffer(w, h, 0, true, true, true);
      this.context3D.present();
      this.__renderer = new GLR(this.context3D);
      // shared tail of the original method
      this.__renderer.__allowSmoothing = 2 != this.get_quality();
      this.__renderer.__pixelRatio = this.window.__scale;
      this.__renderer.__worldTransform = this.__displayMatrix;
      this.__renderer.__stage = this;
      this.__renderer.__resize(w, h);
    };
    S.prototype.__perfGL = orig;
  }
  const attrs = __WIN__.__attributes;
  (attrs.context || (attrs.context = {})).type = "webgl";
  return "renderer set to webgl";
})()
