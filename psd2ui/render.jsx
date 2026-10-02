// Photoshop-side renderer for psd2ui (render.py). Not meant to be run by hand.
// render.py prepends: var CONFIG = {psd, tmpDir, jobs: [{hide, show, transparent, screen, crop}]};
// Jobs come grouped by `screen` (artboard layer id, or null = whole canvas) and, within a screen, with the
// transparent ones last. Each job applies its visibility changes, saves tmpDir/jNNNN.png and restores visibility.
//
// Big multi-artboard PSDs: for every artboard the document is duplicated once, the other artboards are deleted
// and the canvas is cropped to the artboard, so each job toggles a few dozen layers and saves a small PNG instead
// of walking thousands of layers and writing the whole canvas. Layer ids survive duplication, so jobs still
// address layers by id.
// Always works on throwaway documents: an already-open PSD is duplicated, never modified.
(function () {
  var log = [];
  var prevDialogs = app.displayDialogs;
  var prevUnits = app.preferences.rulerUnits;
  app.displayDialogs = DialogModes.NO;
  app.preferences.rulerUnits = Units.PIXELS;  // crop bounds are pixels
  var work = null, sub = null;

  function S(s) { return stringIDToTypeID(s); }
  function isArtboard(id) {
    var r = new ActionReference(); r.putIdentifier(S("layer"), id);
    var d = executeActionGet(r);
    return d.hasKey(S("artboardEnabled")) && d.getBoolean(S("artboardEnabled"));
  }
  function artboardTransparent(doc, id) {
    app.activeDocument = doc;
    if (!isArtboard(id)) return;
    var r = new ActionReference(); r.putIdentifier(S("layer"), id);
    var rect = executeActionGet(r).getObjectValue(S("artboard")).getObjectValue(S("artboardRect"));
    var sel = new ActionDescriptor(), sr = new ActionReference(); sr.putIdentifier(S("layer"), id);
    sel.putReference(charIDToTypeID("null"), sr); executeAction(S("select"), sel, DialogModes.NO);
    var ed = new ActionDescriptor(), er = new ActionReference();
    er.putEnumerated(S("layer"), S("ordinal"), S("targetEnum"));
    ed.putReference(charIDToTypeID("null"), er);
    var ab = new ActionDescriptor();
    ab.putObject(S("artboardRect"), S("classFloatRect"), rect);
    ab.putInteger(S("artboardBackgroundType"), 3);
    ed.putObject(S("artboard"), S("artboard"), ab);
    ed.putInteger(S("changeBackground"), 1);
    executeAction(S("editArtboardEvent"), ed, DialogModes.NO);
  }

  // Per-document state: layers by id, original visibility, what a job changed.
  function Ctx(doc) {
    this.doc = doc; this.byId = {}; this.orig = {}; this.changed = {}; this.boardsTransparent = false;
    var self = this;
    (function walk(container) {
      var ls = container.layers;
      for (var i = 0; i < ls.length; i++) {
        var l = ls[i];
        self.byId[l.id] = l; self.orig[l.id] = l.visible;
        if (l.typename === "LayerSet") walk(l);
      }
    })(doc);
  }
  Ctx.prototype.setVis = function (id, v) {
    var l = this.byId[id];
    if (!l) return;
    if (l.visible !== v) { if (!(id in this.changed)) this.changed[id] = this.orig[id]; l.visible = v; }
  };
  Ctx.prototype.restore = function () {
    for (var id in this.changed) this.byId[id].visible = this.changed[id];
    this.changed = {};
  };
  Ctx.prototype.makeTransparent = function () {
    if (this.boardsTransparent) return;
    for (var b = 0; b < this.doc.layers.length; b++) {
      if (this.doc.layers[b].typename === "LayerSet") artboardTransparent(this.doc, this.doc.layers[b].id);
    }
    this.boardsTransparent = true;
  };

  // Sub-document holding only one artboard, cropped to it.
  function screenDoc(screenId, crop) {
    app.activeDocument = work;
    var d = work.duplicate("__psd2ui_" + screenId);
    app.activeDocument = d;
    for (var i = d.layers.length - 1; i >= 0; i--) {
      var l = d.layers[i];
      if (l.id !== screenId && l.typename === "LayerSet" && isArtboard(l.id)) l.remove();
    }
    if (crop) d.crop([crop[0], crop[1], crop[2], crop[3]]);
    return d;
  }

  try {
    // Throwaway documents left by an interrupted earlier run (killed mid-script) eat memory: close them.
    for (var i = app.documents.length - 1; i >= 0; i--) {
      if (app.documents[i].name.indexOf("__psd2ui") === 0) app.documents[i].close(SaveOptions.DONOTSAVECHANGES);
    }
    var src = File(CONFIG.psd);
    for (var i = 0; i < app.documents.length; i++) {
      var d = app.documents[i];
      var same = false;
      try { same = d.fullName.fsName === src.fsName; } catch (e) {}
      if (same) { app.activeDocument = d; work = d.duplicate("__psd2ui__"); break; }
    }
    if (!work) {
      var before = app.documents.length;
      var opened = app.open(src);
      // Path comparison can miss (unicode normalisation, symlinks): if open() did not add a
      // document, it returned the user's already-open one -> work on a duplicate instead.
      work = app.documents.length > before ? opened : opened.duplicate("__psd2ui__");
    }
    app.activeDocument = work;
    if (work.bitsPerChannel !== BitsPerChannelType.EIGHT) work.bitsPerChannel = BitsPerChannelType.EIGHT;

    var main = null, ctx = null, current = "none";
    var png = new PNGSaveOptions(); png.compression = 1; png.interlaced = false;
    for (var j = 0; j < CONFIG.jobs.length; j++) {
      var job = CONFIG.jobs[j];
      var name = "j" + ("000" + j).slice(-4) + ".png";
      try {
        var key = job.screen === null || job.screen === undefined ? "canvas" : String(job.screen);
        if (key !== current) {
          if (sub) { sub.close(SaveOptions.DONOTSAVECHANGES); sub = null; }
          if (key === "canvas") {
            if (!main) main = new Ctx(work);
            ctx = main;
          } else {
            sub = screenDoc(job.screen, job.crop);
            ctx = new Ctx(sub);
          }
          current = key;
        }
        app.activeDocument = ctx.doc;
        if (job.transparent) ctx.makeTransparent();
        for (var k = 0; k < job.show.length; k++) ctx.setVis(job.show[k], true);
        for (var k = 0; k < job.hide.length; k++) ctx.setVis(job.hide[k], false);
        ctx.doc.saveAs(File(CONFIG.tmpDir + "/" + name), png, true, Extension.LOWERCASE);
        log.push("ok " + j);
      } catch (e) {
        log.push("fail " + j + " " + e.message);
      }
      if (ctx) { try { ctx.restore(); } catch (e) {} }
    }
  } catch (e) {
    log.push("fatal " + e.message);
  } finally {
    if (sub) { try { sub.close(SaveOptions.DONOTSAVECHANGES); } catch (e) {} }
    if (work) { try { work.close(SaveOptions.DONOTSAVECHANGES); } catch (e) {} }
    app.displayDialogs = prevDialogs;
    app.preferences.rulerUnits = prevUnits;
  }
  return log.join("\n");
})();
