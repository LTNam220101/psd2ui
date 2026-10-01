// Photoshop-side renderer for psd2ui (render.py). Not meant to be run by hand.
// render.py prepends: var CONFIG = {psd, tmpDir, jobs: [{hide: [ids], show: [ids], transparent: bool}]};
// Each job applies the visibility changes, saves the full canvas (transparency kept) to
// tmpDir/jNNN.png and restores visibility. Jobs with transparent=true come last: from the first
// such job on, artboard backgrounds are transparent.
// Always works on a throwaway document: an already-open PSD is duplicated, never modified.
(function () {
  var log = [];
  var prevDialogs = app.displayDialogs;
  app.displayDialogs = DialogModes.NO;
  var work = null;
  try {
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

    var byId = {}, orig = {};
    (function walk(container) {
      var ls = container.layers;
      for (var i = 0; i < ls.length; i++) {
        var l = ls[i];
        byId[l.id] = l; orig[l.id] = l.visible;
        if (l.typename === "LayerSet") walk(l);
      }
    })(work);

    var changed = {};
    function setVis(id, v) {
      var l = byId[id];
      if (!l) return;
      if (l.visible !== v) { if (!(id in changed)) changed[id] = orig[id]; l.visible = v; }
    }
    function restore() { for (var id in changed) byId[id].visible = changed[id]; changed = {}; }

    function S(s) { return stringIDToTypeID(s); }
    function artboardTransparent(id) {
      var r = new ActionReference(); r.putIdentifier(S("layer"), id);
      var desc = executeActionGet(r);
      if (!desc.hasKey(S("artboardEnabled")) || !desc.getBoolean(S("artboardEnabled"))) return;
      var rect = desc.getObjectValue(S("artboard")).getObjectValue(S("artboardRect"));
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
    var boardsTransparent = false;

    var png = new PNGSaveOptions(); png.compression = 1; png.interlaced = false;
    for (var j = 0; j < CONFIG.jobs.length; j++) {
      var job = CONFIG.jobs[j];
      var name = "j" + ("00" + j).slice(-3) + ".png";
      try {
        if (job.transparent && !boardsTransparent) {
          for (var b = 0; b < work.layers.length; b++) {
            if (work.layers[b].typename === "LayerSet") artboardTransparent(work.layers[b].id);
          }
          boardsTransparent = true;
        }
        for (var k = 0; k < job.show.length; k++) setVis(job.show[k], true);
        for (var k = 0; k < job.hide.length; k++) setVis(job.hide[k], false);
        work.saveAs(File(CONFIG.tmpDir + "/" + name), png, true, Extension.LOWERCASE);
        log.push("ok " + j);
      } catch (e) {
        log.push("fail " + j + " " + e.message);
      }
      restore();
    }
  } catch (e) {
    log.push("fatal " + e.message);
  } finally {
    if (work) { try { work.close(SaveOptions.DONOTSAVECHANGES); } catch (e) {} }
    app.displayDialogs = prevDialogs;
  }
  return log.join("\n");
})();
