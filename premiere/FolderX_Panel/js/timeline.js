/* FolderX panel - "Name timeline" tab.
   Gives unnamed items on the active timeline a short general name (what the item is doing),
   and saves a timeline map (every item + the words spoken under it) for other AIs. */
(function () {
  "use strict";
  const P = window.FX_PANEL;
  const { api, host, ask, show, busy, esc, pathLib, fs } = P;
  const $ = (id) => document.getElementById(id);
  const T = { read: null, rows: [], undoKey: "" };

  // ------------------------------------------------------------ what counts as "no real name"
  const GENERIC = [
    /^adjustment layer( \d+)?$/i, /^graphic( \d+)?$/i, /^nested sequence \d+$/i, /^sequence \d+$/i,
    /^(black video|color matte|transparent video|bars and tone|universal counting leader|hd bars and tone)/i,
    /^untitled/i, /^\d+$/, /^new text layer/i, /^text( \d+)?$/i, /^shape( \d+)?$/i,
  ];
  const CAMERA = /^(c\d{3,5}|dsc_?\d+|dscf\d+|img_?\d+|mvi_?\d+|gx\d+|gopr\d+|gh\d+|dji_?\d+|pxl_\d+|vid_?\d+|mah\d+|a\d{3}_c\d+|clip\d+|\d{6,}[_-]?\d*|screen ?recording.*|screenshot.*|whatsapp (image|video).*|capture.*)$/i;
  const IMAGE_EXT = /\.(png|jpe?g|webp|gif|bmp|tiff?|psd|ai|heic|svg)$/i;
  const AUDIO_EXT = /\.(wav|mp3|aif|aiff|m4a|aac|flac|ogg)$/i;

  function stem(p) { return pathLib.basename(String(p || "")).replace(/\.[^.]+$/, ""); }
  function isGeneric(item) {
    const name = String(item.name || "").trim();
    if (!name) return true;
    if (GENERIC.some((r) => r.test(name))) return true;
    const s = name.replace(/\.[a-z0-9]{2,4}$/i, "");
    if (CAMERA.test(s)) return true;
    if (!/[a-z]{3,}/i.test(s)) return true;                              // "001", "A_12", hashes
    if (/^[0-9a-f]{8,}$/i.test(s.replace(/[-_]/g, ""))) return true;     // random ids
    return false;
  }

  // ------------------------------------------------------------ naming
  const EFFECTS = [
    [/blur/i, "Blur"], [/lumetri/i, "Color grade"], [/warp stabilizer/i, "Stabilize"], [/ultra key|color key|chroma/i, "Green screen key"],
    [/^crop$/i, "Crop"], [/sharpen/i, "Sharpen"], [/mosaic/i, "Pixelate"], [/black & white|tint/i, "Black and white"],
    [/brightness|contrast|levels|curves/i, "Brightness"], [/noise|grain/i, "Grain"], [/drop shadow/i, "Shadow"],
    [/glow/i, "Glow"], [/lens distortion/i, "Lens distortion"], [/turbulent|wave warp|warp/i, "Warp"], [/mirror/i, "Mirror"],
    [/^transform$/i, "Transform"], [/offset/i, "Offset"], [/echo/i, "Echo"], [/vignette/i, "Vignette"], [/flip/i, "Flip"],
    [/track matte/i, "Track matte"], [/ramp|gradient/i, "Gradient"], [/lens flare/i, "Lens flare"],
  ];
  function effectWords(item) {
    const words = [];
    (item.effects || []).forEach((e) => {
      const hit = EFFECTS.find(([r]) => r.test(e));
      words.push(hit ? hit[1] : e);
    });
    (item.motion || []).forEach((m) => words.push(m));
    return [...new Set(words)];
  }
  function cleanWords(s) {
    return String(s || "").replace(/\.[a-z0-9]{2,4}$/i, "").replace(/[_]+/g, " ").replace(/([a-z])-(?=[A-Za-z])/g, "$1 ")
      .replace(/\s+\d{1,3}$/, "").replace(/\s+/g, " ").trim();
  }
  function shortText(s, n) {
    s = String(s || "").replace(/[\r\n]+/g, " ").replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n - 1).trim() + "…" : s;
  }
  const ROLL = [[/^a-?roll/i, "AROLL"], [/^b-?roll/i, "BROLL"], [/drone|aerial/i, "DRONE"], [/product/i, "PRODUCT"],
                [/social|proof|review|payment/i, "PROOF"], [/screen/i, "SCREEN"], [/interview/i, "AROLL"], [/audio|music/i, "AUDIO"]];
  function rollOf(category) {
    const first = String(category || "").split("/")[0];
    const hit = ROLL.find(([r]) => r.test(first));
    return hit ? hit[1] : (first ? first.replace(/[^A-Za-z]/g, "").toUpperCase().slice(0, 8) : "");
  }
  function folderxWhat(fx) {
    if (!fx || !fx.found) return "";
    if (fx.new_filename) {
      let s = stem(fx.new_filename);
      const first = String(fx.category || "").split("/")[0];
      if (first && s.toLowerCase().startsWith(first.toLowerCase())) s = s.slice(first.length);
      return cleanWords(s.replace(/^[_\s-]+/, ""));
    }
    return shortText(fx.description, 40);
  }

  function kindOf(item) {
    const label = item.projectName || item.name || "";
    if (item.isSequence) return "nest";
    if (item.isAdjustment || /^adjustment layer/i.test(label)) return "adjustment";
    if (item.trackType === "V" && (item.isMGT || /\.(mogrt|aegraphic)$/i.test(item.media) ||
        (!item.media && (item.text.length || /^graphic/i.test(item.name))))) return "text";
    if (!item.media && /(black video|color matte|transparent video|bars and tone)/i.test(label)) return "solid";
    if (item.trackType === "V" && !item.media && item.shapes) return "shape";
    if (item.trackType === "A") return "audio";
    if (IMAGE_EXT.test(item.media)) return "image";
    if (item.media) return "video";
    return "other";
  }

  // a name for one item; info = {fx: lookup by media path, ai: label by media path}
  function nameFor(item, info, depth) {
    const kind = kindOf(item);
    const fx = info.fx[item.media];
    const fxWhat = folderxWhat(fx);
    const motion = (item.motion || []).length ? " + " + [...new Set(item.motion)].join(" + ") : "";
    const dur = item.end - item.start;
    let prefix = "", what = "";
    if (kind === "adjustment") { prefix = "ADJ"; what = effectWords(item).slice(0, 3).join(" + ") || "Empty adjustment"; }
    else if (kind === "text") { prefix = "TEXT"; what = item.text.length ? "\"" + shortText(item.text.join(" / "), 38) + "\"" : (item.projectName && !isGeneric({ name: item.projectName }) ? item.projectName : "Graphic"); }
    else if (kind === "shape") { prefix = "SHAPE"; what = "Graphic shape" + motion; }
    else if (kind === "solid") { prefix = "SOLID"; what = /black/i.test(item.projectName || item.name) ? "Black background" : "Color background"; }
    else if (kind === "nest") { prefix = "NEST"; what = nestWhat(item, info, depth); }
    else if (kind === "audio") {
      prefix = fx && fx.found ? (rollOf(fx.category) === "AROLL" ? "VOICE" : "AUDIO") : dur < 4 ? "SFX" : dur > 25 ? "MUSIC" : "AUDIO";
      what = fxWhat || cleanWords(stem(item.media)) || "Audio";
      if (CAMERA.test(stem(item.media))) what = prefix === "SFX" ? "Sound effect" : "Audio";
    }
    else {
      prefix = fx && fx.found ? (rollOf(fx.category) || (kind === "image" ? "IMG" : "CLIP")) : kind === "image" ? "IMG" : "CLIP";
      what = fxWhat || info.ai[item.media + "@" + aiTime(item)] || (!CAMERA.test(stem(item.media)) && /[a-z]{3,}/i.test(stem(item.media)) ? cleanWords(stem(item.media)) : "");
      if (!what) return { kind, prefix, what: "", name: item.name, unknown: true };   // nothing to go on: keep its name
      what += motion;
    }
    if (kind === "text" || kind === "nest") what += motion;
    return { kind, prefix, what, name: prefix + " - " + what };
  }

  function nestWhat(item, info, depth) {
    const inner = (item.nested && item.nested.items) || [];
    if (!inner.length) return item.nested ? (item.nested.audioClips ? "Audio only" : "Empty") : "Sequence";
    const texts = [].concat(...inner.map((i) => i.text || [])).filter(Boolean);
    const named = inner.map((i) => nameFor(i, info, (depth || 0) + 1));
    const counts = {};
    named.forEach((n) => (counts[n.kind] = (counts[n.kind] || 0) + 1));
    if (texts.length >= 2 && (counts.text || 0) >= 2) return `Text slide "${shortText(texts[0], 26)}" (${texts.length} lines)`;
    if (texts.length) {
      const media = named.find((n) => ["video", "image"].includes(n.kind) && n.what);
      return `"${shortText(texts[0], 30)}"` + (media ? " over " + media.what.toLowerCase() : "");
    }
    const parts = [...new Set(named.filter((n) => n.kind !== "adjustment" && n.what).map((n) => n.what))].slice(0, 2);
    return parts.length ? parts.join(" + ") + (named.length > 2 ? ` (${named.length} layers)` : "") : `${named.length} layers`;
  }

  const aiTime = (item) => Math.round(((item.inPoint || 0) + Math.max(0, (item.end - item.start)) / 2) * 10) / 10;


  // ------------------------------------------------------------ Asif's 14 visual types ("Long form content Analysis")
  const QUESTION = /\?\s*$/;
  const NUMBERED = /^(sign|tip|step|point|reason|mistake|way|rule|day|week|myth|fact|habit|food|thing|secret|lesson|part)\s*#?\s*\d+\b/i;
  const TITLE_COUNT = /^\s*(\d+|three|four|five|six|seven|eight|nine|ten)\s+[a-z]/i;
  const AI3D = /(veo|kling|runway|sora|seedance|hailuo|luma|pika|omni|higgsfield|midjourney|cgi|3d[_ -]?render|ai[_ -]?(gen|video|3d))/i;
  const ARTICLE = /(article|study|pubmed|journal|research|paper|highlight)/i;
  const SOCIAL = /(instagram|insta|threads|reddit|tiktok|twitter|x\.com|facebook|linkedin|youtube[_ -]?comment|social)/i;

  const cleanLabel = (s, n) => shortText(String(s || "").replace(/#\s*(\d)/g, "$1").replace(/[:：]\s*$/, "").replace(/\s*\/\s*/g, " "), n || 48);
  const mid = (i) => (i.start + i.end) / 2;
  const wordCount = (s) => String(s || "").trim().split(/\s+/).filter(Boolean).length;

  function isAroll(item, info) {
    if (!item || !item.media || IMAGE_EXT.test(item.media)) return false;
    const fx = info.fx[item.media];
    if (fx && fx.found && fx.category) return rollOf(fx.category) === "AROLL";
    return item.trackType === "V" && item.trackIndex === 1;
  }
  // topmost clip on a lower video track under this item's middle
  function under(item, items) {      // skips other text/shape layers: the picture underneath
    const t = mid(item);
    return items.filter((o) => o !== item && o.trackType === "V" && o.trackIndex < item.trackIndex && o.start <= t && o.end >= t && !o.disabled
        && !["text", "shape", "adjustment"].includes(kindOf(o)))
      .sort((a, b) => b.trackIndex - a.trackIndex)[0] || null;
  }
  // text/shape layers on higher tracks over this item's middle
  function over(item, items) {
    const t = mid(item);
    return items.filter((o) => o !== item && o.trackType === "V" && o.trackIndex > item.trackIndex && o.start <= t && o.end >= t && !o.disabled);
  }
  function zoomOf(item) {
    const z = (item.motion || []).find((m) => /^zoom/i.test(m));
    return z ? z.toUpperCase() : "";
  }

  // returns {vtype, vlabel, rename} | {unsure: true} | null
  function visualType(item, items, info, base) {
    if (item.trackType !== "V") return null;
    const kind = kindOf(item);
    const texts = (item.text || []).filter(Boolean);
    const all = texts.join(" ");
    if (kind === "adjustment") {
      const z = zoomOf(item);
      if (!z) return null;
      const rest = effectWords(item).filter((w) => !/^zoom/i.test(w) && w !== "Transform");
      return { vtype: z.startsWith("ZOOM OUT") ? "ZOOM OUT" : "ZOOM IN", vlabel: rest.slice(0, 2).join(" + "), rename: true };
    }
    if (kind === "video" || kind === "image") {
      const where = (item.media || "") + " " + (item.name || "");
      if (isAroll(item, info)) return { vtype: "AROLL" };
      if (kind === "video" && AI3D.test(where)) return { vtype: "AI 3D", vlabel: base.what, rename: true };
      if (SOCIAL.test(where)) return { vtype: "SOCIAL", vlabel: base.what, rename: true };
      if (ARTICLE.test(where)) return { vtype: "ARTICLE", vlabel: base.what, rename: true };
      const tops = over(item, items).filter((o) => ["text", "shape"].includes(kindOf(o)));
      const labels = tops.reduce((n, o) => n + Math.max(1, (o.text || []).length), 0);
      if (labels >= 2) return { vtype: kind === "image" ? "CALLOUT" : "BROLL + ANNOTATION" };
      if (labels === 1) return { vtype: "BROLL + TEXT" };
      return { vtype: "BROLL" };
    }
    if (kind === "text" || kind === "shape") {
      if (texts.some((x) => QUESTION.test(x))) return { vtype: "QUESTION", vlabel: cleanLabel(texts.find((x) => QUESTION.test(x)), 60), rename: true };
      if (texts.length <= 3 && texts.some((x) => NUMBERED.test(x))) return { vtype: "KEY POINT", vlabel: cleanLabel(texts.join(" ")), rename: true };
      const below = under(item, items);
      if (below && ["video", "image"].includes(kindOf(below)) && !isAroll(below, info)) {
        const layers = over(below, items).filter((o) => kindOf(o) === "text");
        const annotation = texts.length >= 2 || item.shapes > 0 || layers.length >= 2;
        if (annotation) {
          const labels = [].concat(...layers.map((o) => o.text || [])).filter(Boolean);
          const what = labels.length >= 2 ? labels.slice(0, 3).join(", ") + (labels.length > 3 ? ` +${labels.length - 3}` : "") : texts.join(" / ");
          return { vtype: kindOf(below) === "image" ? "CALLOUT" : "BROLL + ANNOTATION", vlabel: cleanLabel(what, 44), rename: true };
        }
        return { vtype: "BROLL + TEXT", vlabel: texts.length ? `"${cleanLabel(all, 40)}"` : "", rename: true };
      }
      if (below && isAroll(below, info) && texts.length && texts.length <= 2 && wordCount(all) <= 7)
        return { vtype: "LOWER THIRD", vlabel: cleanLabel(all, 48), rename: true };
      return { unsure: true };
    }
    if (kind === "nest") {
      const inner = (item.nested && item.nested.items) || [];
      const itexts = [].concat(...inner.map((i) => i.text || [])).filter(Boolean);
      const media = inner.filter((i) => ["video", "image"].includes(kindOf(i)));
      // the speaker in a small box = the same footage as the main A-roll (or footage FolderX calls A-roll)
      const arollMedia = new Set(items.filter((i) => isAroll(i, info)).map((i) => i.media));
      const speaker = (i) => arollMedia.has(i.media) || (info.fx[i.media] && info.fx[i.media].found && rollOf(info.fx[i.media].category) === "AROLL");
      const images = media.filter((i) => !speaker(i));
      const pip = media.some(speaker);
      const title = itexts.find((x) => /[:：]\s*$/.test(x)) || itexts.find((x) => TITLE_COUNT.test(x)) || itexts[0] || "";
      const numbered = itexts.filter((x) => NUMBERED.test(x)).length;
      if (itexts.length && itexts.length <= 3 && itexts.some((x) => QUESTION.test(x)))
        return { vtype: "QUESTION", vlabel: cleanLabel(itexts.find((x) => QUESTION.test(x)), 60), rename: true };
      if (numbered >= 2 || (TITLE_COUNT.test(title) && itexts.length >= 4 && !images.length))
        return { vtype: "VISUAL POINT", vlabel: cleanLabel(title), rename: true };
      if (numbered === 1 && itexts.length <= 3 && !images.length) return { vtype: "KEY POINT", vlabel: cleanLabel(itexts.join(" ")), rename: true };
      if (pip && itexts.length >= 3) return { vtype: "BULLETS", vlabel: cleanLabel(title), rename: true };
      if (images.length >= 2 && images.length <= 4 && /(cause|same|lead|result|because|→|->|turns into|becomes)/i.test(itexts.join(" ")))
        return { vtype: "A TO B", vlabel: cleanLabel(title), rename: true };
      if (images.length >= 3) return { vtype: "GRID", vlabel: cleanLabel(title, 40) + ` (${images.length} images)`, rename: true };
      if (images.length === 1 && itexts.length >= 3) return { vtype: "CALLOUT", vlabel: cleanLabel(title), rename: true };
      if (images.length === 1 && itexts.length === 1) return { vtype: kindOf(images[0]) === "image" ? "CALLOUT" : "BROLL + TEXT", vlabel: `"${cleanLabel(itexts[0], 40)}"`, rename: true };
      return { unsure: true, hint: title };
    }
    return null;
  }

  // AI fallback: one frame of what's on screen -> one of the visual types
  async function classifyByFrame(item, k) {
    const dir = pathLib.join(P.dataDir(), "frames");
    fs.mkdirSync(dir, { recursive: true });
    const file = pathLib.join(dir, `frame_${Date.now()}_${k}.png`);
    await host("exportFrame", { time: mid(item), path: file.replace(/\\/g, "/") });
    let found = "";
    for (let w = 0; w < 60 && !found; w++) {
      for (const f of [file, file + ".png"]) if (fs.existsSync(f) && fs.statSync(f).size > 0) found = f;
      if (!found) await new Promise((r) => setTimeout(r, 100));
    }
    if (!found) throw new Error("Premiere didn't save the frame");
    await new Promise((r) => setTimeout(r, 150));     // let Premiere finish writing
    try {
      const texts = (item.text || []).concat(...(((item.nested && item.nested.items) || []).map((i) => i.text || [])));
      return await api("/api/premiere/classify", { image: found, texts });
    } finally {
      try { fs.unlinkSync(found); } catch (e) {}
    }
  }

  // ------------------------------------------------------------ spoken words under each item
  function speechRanges(items, fxByPath) {
    // speech sources: audio clips (and their video) that FolderX transcribed
    const sources = items.filter((i) => i.trackType === "A" && i.media && fxByPath[i.media] && fxByPath[i.media].found);
    return items.map((item) => {
      let best = null, bestOverlap = 0;
      sources.forEach((s) => {
        const a = Math.max(item.start, s.start), b = Math.min(item.end, s.end);
        if (b - a > bestOverlap) { bestOverlap = b - a; best = s; }
      });
      if (!best || bestOverlap < 0.2) return null;
      const a = Math.max(item.start, best.start), b = Math.min(item.end, best.end);
      return { asset_id: fxByPath[best.media].asset_id, start: best.inPoint + (a - best.start), end: best.inPoint + (b - best.start) };
    });
  }

  // ------------------------------------------------------------ main flow
  async function readTimeline() {
    show("nameMsg", "");
    if (!P.state.online) return show("nameMsg", "Start FolderX first.", "bad");
    const btn = $("readBtn");
    busy(btn, true, "Reading timeline…");
    $("readProgress").textContent = "";
    try {
      const read = await host("readTimeline");
      T.read = read;
      const items = read.items;
      const all = items.concat(...items.map((i) => (i.nested && i.nested.items) || []));
      const paths = [...new Set(all.map((i) => i.media).filter(Boolean))];
      const fx = {};
      if (paths.length) {
        const lookup = await api("/api/premiere/lookup", { paths });
        lookup.items.forEach((r, k) => (fx[paths[k]] = r));
      }
      const info = { fx, ai: {} };

      // words spoken under each item
      const ranges = speechRanges(items, fx);
      const wanted = ranges.map((r) => r || { asset_id: 0, start: 0, end: 0 });
      let words = [];
      if (ranges.some(Boolean)) words = (await api("/api/premiere/words", { ranges: wanted })).words;

      // AI labels for footage FolderX doesn't know
      const onlyGeneric = $("optGeneric").checked;
      if ($("optAI").checked) {
        const need = all.filter((i) => ["video", "image"].includes(kindOf(i)) && i.media && !(fx[i.media] && fx[i.media].ready)
          && (!onlyGeneric || isGeneric(i) || items.indexOf(i) < 0)          // nest children help name their nest
          && (CAMERA.test(stem(i.media)) || !/[a-z]{3,}/i.test(stem(i.media))));
        const unique = [...new Map(need.map((i) => [i.media + "@" + aiTime(i), i])).values()].slice(0, 60);
        for (let k = 0; k < unique.length; k++) {
          $("readProgress").textContent = `Looking at clip ${k + 1} of ${unique.length}…`;
          try {
            const r = await api("/api/premiere/describe", { path: unique[k].media, time: aiTime(unique[k]) });
            if (r.label) info.ai[unique[k].media + "@" + aiTime(unique[k])] = r.label.charAt(0).toUpperCase() + r.label.slice(1);
          } catch (e) { /* keep going: the name falls back to the file name */ }
        }
        $("readProgress").textContent = "";
      }

      // names (linked audio gets the same name as its video)
      const rows = items.map((item, k) => {
        const n = nameFor(item, info, 0);
        const spoken = (words[k] || "").trim();
        return { item, ...n, spoken, generic: isGeneric(item), fx: fx[item.media] };
      });
      // your visual types (rules first; the AI looks at a frame only when the rules aren't sure)
      rows.forEach((r) => {
        const v = visualType(r.item, items, info, r);
        if (!v) return;
        if (v.unsure) { r.unsure = true; r.hint = v.hint; return; }
        r.visualType = v.vtype;
        if (v.rename) r.typed = { vtype: v.vtype, vlabel: v.vlabel };
      });
      if ($("optAI").checked) {
        const unsure = rows.filter((r) => r.unsure).slice(0, 40);
        for (let k = 0; k < unsure.length; k++) {
          $("readProgress").textContent = `Looking at graphic ${k + 1} of ${unsure.length} (${P.time(unsure[k].item.start)})…`;
          try {
            const c = await classifyByFrame(unsure[k].item, k);
            if (c.type) {
              const ownText = (unsure[k].item.text || []).join(" ") || unsure[k].hint || "";
              unsure[k].visualType = c.type;
              unsure[k].typed = { vtype: c.type, vlabel: cleanLabel(ownText || c.label, 48) };
              unsure[k].unsure = false;
            }
          } catch (e) { $("readProgress").textContent = "Frame check skipped: " + e.message; break; }
        }
        $("readProgress").textContent = "";
      }
      rows.forEach((r) => {
        if (!r.typed) return;
        r.name = r.typed.vtype + (r.typed.vlabel ? " - " + r.typed.vlabel : "");
        r.what = r.typed.vlabel || r.what;
        r.unknown = false;
      });

      const videoByKey = {};
      rows.forEach((r) => { if (r.item.trackType === "V" && r.item.media) videoByKey[r.item.media + "@" + r.item.startTicks] = r; });
      rows.forEach((r) => {
        const v = r.item.trackType === "A" && videoByKey[r.item.media + "@" + r.item.startTicks];
        if (v) { r.name = v.name; r.linked = true; }
      });
      const addWords = $("optWordsInName").checked;
      rows.forEach((r) => {
        if (addWords && r.spoken && r.kind !== "audio") r.name += ` @ "${shortText(r.spoken, 32)}"`;
        r.name = r.name.slice(0, 90);
        r.change = !r.unknown && (!onlyGeneric || r.generic) && r.name !== r.item.name;
      });
      T.rows = rows;
      renderNames();
    } catch (e) {
      show("nameMsg", e.message, "bad");
    } finally {
      busy(btn, false);
      $("readProgress").textContent = "";
      refreshUndoNames();
    }
  }

  function renderNames() {
    const rows = T.rows, change = rows.filter((r) => r.change);
    const unknown = rows.filter((r) => r.unknown && (r.generic || !$("optGeneric").checked)).length;
    const kept = rows.length - change.length - unknown;
    $("nameCard").style.display = "block";
    $("nameChips").innerHTML = `<span class="chip good">${change.length} to rename</span>` +
      (kept ? `<span class="chip done">${kept} keep their name</span>` : "") +
      (unknown ? `<span class="chip warn" title="Turn on the AI option, or analyze their folder in FolderX">${unknown} couldn't tell what they are</span>` : "") +
      `<span class="chip">${esc(T.read.sequence)}</span>`;
    const sorted = change.slice().sort((a, b) => a.item.start - b.item.start || a.item.track.localeCompare(b.item.track));
    $("nameList").innerHTML = sorted.slice(0, 400).map((r) =>
      `<div class="li"><div class="from"><span class="tk">${r.item.track}</span><span class="when">${P.time(r.item.start)}</span>${esc(r.item.name)}</div>` +
      `<div class="to"><i>→</i> <b>${esc(r.name)}</b></div></div>`).join("") ||
      `<div class="li note">Every item already has a real name.</div>`;
    $("renameBtn").disabled = !change.length;
    $("renameBtn").textContent = change.length ? `Rename ${change.length} item${change.length > 1 ? "s" : ""}` : "Rename items";
    $("saveMapBtn").disabled = false;
  }

  // ------------------------------------------------------------ timeline map file
  function timecode(sec, fps) {
    fps = fps || 30;
    const f = Math.round(sec * fps), r = Math.round(fps);
    const ff = f % r, s = Math.floor(f / r);
    return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60, ff].map((n) => String(n).padStart(2, "0")).join(":");
  }
  function mapPath() {
    const read = T.read;
    const safe = (s) => String(s || "").replace(/[\\/:*?"<>|]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 60);
    const file = `${safe(stem(read.projectPath || read.project) || "Project")} - ${safe(read.sequence)} - timeline map.json`;
    const dir = read.projectPath ? pathLib.dirname(read.projectPath) : pathLib.join(P.dataDir(), "timeline maps");
    return pathLib.join(dir, file);
  }
  function saveMap(renamed) {
    const read = T.read;
    const items = T.rows.slice().sort((a, b) => a.item.start - b.item.start || a.item.track.localeCompare(b.item.track)).map((r) => {
      const it = r.item, finalName = renamed && r.change ? r.name : it.name;
      const entry = {
        track: it.track, start: timecode(it.start, read.fps), end: timecode(it.end, read.fps),
        start_seconds: +it.start.toFixed(3), end_seconds: +it.end.toFixed(3),
        name: finalName, suggested_name: r.name, kind: r.kind, visual_type: r.visualType || undefined, what: r.what,
      };
      if (finalName !== it.name || r.change) entry.original_name = it.name;
      if (it.media) { entry.source = it.media; entry.source_in = +it.inPoint.toFixed(3); entry.source_out = +it.outPoint.toFixed(3); }
      if (it.text.length) entry.text = it.text;
      const fx = effectWords(it);
      if (fx.length) entry.effects = fx;
      if (r.fx && r.fx.found) entry.folderx = { category: r.fx.category, file_name: r.fx.new_filename, description: r.fx.description };
      if (it.nested) entry.inside = (it.nested.items || []).map((i) => ({ track: i.track, name: i.name, text: i.text.length ? i.text : undefined, source: i.media || undefined }));
      if (r.spoken) entry.spoken = r.spoken;
      if (it.disabled) entry.disabled = true;
      return entry;
    });
    const data = {
      about: "Timeline map made by the FolderX panel in Premiere Pro. One entry per item on the timeline: what it is, " +
             "where it sits, its text/effects, and the words spoken under it (from FolderX transcripts). " +
             "visual_type uses the editor's visual types: VISUAL POINT, KEY POINT, BULLETS, BROLL, BROLL + ANNOTATION, " +
             "BROLL + TEXT, AI 3D, ARTICLE, SOCIAL, PROCESS, LIST, A TO B, GRID, CALLOUT, LOWER THIRD, QUESTION, ZOOM IN/OUT, AROLL.",
      project: read.project, sequence: read.sequence, fps: read.fps ? +read.fps.toFixed(3) : null,
      duration: timecode(read.end, read.fps), made_at: new Date().toISOString(), items,
    };
    const file = mapPath();
    fs.mkdirSync(pathLib.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify(data, null, 2), "utf8");
    return file;
  }

  // ------------------------------------------------------------ rename + undo
  function undoFile() {
    const key = ((T.read && (T.read.projectPath || T.read.project)) || P.state.projectPath || "project").replace(/[^a-z0-9]+/gi, "_").slice(-120);
    return pathLib.join(P.dataDir(), "premiere_undo", key + "__names.json");
  }
  function readUndo() { try { return JSON.parse(fs.readFileSync(undoFile(), "utf8")); } catch (e) { return []; } }
  function writeUndo(stack) {
    fs.mkdirSync(pathLib.dirname(undoFile()), { recursive: true });
    fs.writeFileSync(undoFile(), JSON.stringify(stack.slice(-10)), "utf8");
  }
  function refreshUndoNames() { $("undoNamesBtn").disabled = !readUndo().length; }
  const ref = (it, name) => ({ nodeId: it.nodeId, trackType: it.trackType, trackIndex: it.trackIndex, startTicks: it.startTicks, name });

  async function renameAll() {
    const change = T.rows.filter((r) => r.change);
    if (!change.length) return;
    const yes = await ask(`Rename ${change.length} item${change.length > 1 ? "s" : ""} on "${T.read.sequence}"? Only the clip names on this timeline change, and you can undo.`, "Rename");
    if (!yes) return;
    const btn = $("renameBtn");
    busy(btn, true, "Renaming…");
    try {
      const result = await host("renameItems", { sequenceId: T.read.sequenceId, sequenceName: T.read.sequence, items: change.map((r) => ref(r.item, r.name)) });
      const stack = readUndo();
      stack.push({ at: new Date().toISOString(), sequenceId: T.read.sequenceId, sequenceName: T.read.sequence,
                   items: change.map((r) => ref(r.item, r.item.name)) });
      writeUndo(stack);
      let file = "";
      try { file = saveMap(true); } catch (e) { /* renaming worked; the map is optional */ }
      show("nameMsg", `Renamed ${result.done} item${result.done === 1 ? "" : "s"}.` + (file ? ` Timeline map saved: ${pathLib.basename(file)}` : "") +
        (result.errors.length ? ` ${result.errors.length} failed: ${result.errors[0]}` : ""), result.errors.length ? "bad" : "good");
      change.forEach((r) => { r.item.name = r.name; r.change = false; });
      renderNames();
    } catch (e) {
      show("nameMsg", e.message, "bad");
    } finally {
      busy(btn, false);
      $("renameBtn").disabled = !T.rows.some((r) => r.change);
      refreshUndoNames();
    }
  }

  async function undoNames() {
    const stack = readUndo(), last = stack[stack.length - 1];
    if (!last) return;
    const yes = await ask(`Give ${last.items.length} item${last.items.length > 1 ? "s" : ""} on "${last.sequenceName}" their old names back?`, "Undo");
    if (!yes) return;
    try {
      const result = await host("renameItems", last);
      stack.pop(); writeUndo(stack);
      show("nameMsg", `Restored ${result.done} name${result.done === 1 ? "" : "s"}.` + (result.errors.length ? ` ${result.errors.length} not found.` : ""), "good");
      $("nameCard").style.display = "none"; $("renameBtn").disabled = true;
    } catch (e) {
      show("nameMsg", e.message, "bad");
    }
    refreshUndoNames();
  }

  $("readBtn").onclick = readTimeline;
  $("renameBtn").onclick = renameAll;
  $("undoNamesBtn").onclick = undoNames;
  $("saveMapBtn").onclick = () => {
    try { const file = saveMap(false); show("nameMsg", "Timeline map saved: " + file, "good"); }
    catch (e) { show("nameMsg", "Couldn't save the map: " + e.message, "bad"); }
  };
  ["optGeneric", "optWordsInName"].forEach((id) => $(id).addEventListener("change", () => { if (T.rows.length) readTimeline(); }));
  setTimeout(refreshUndoNames, 500);

  // for tests
  window.FX_TIMELINE = { isGeneric, nameFor, kindOf };
})();
