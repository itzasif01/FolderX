/* FolderX panel for Premiere Pro.
   Talks to the FolderX app running on this PC (its local server) and to Premiere (host/folderx.jsx). */
(function () {
  "use strict";

  const nodeRequire = typeof require === "function" ? require : (window.cep_node && window.cep_node.require);
  const http = nodeRequire("http");
  const fs = nodeRequire("fs");
  const pathLib = nodeRequire("path");
  const os = nodeRequire("os");
  const child = nodeRequire("child_process");
  const IS_WIN = process.platform === "win32";

  const $ = (id) => document.getElementById(id);
  const state = { bridge: null, online: false, items: [], plan: [], pending: [], polling: null, project: "", projectPath: "" };

  // ------------------------------------------------------------ files on this PC
  function dataDir() {
    if (IS_WIN) return pathLib.join(process.env.LOCALAPPDATA || pathLib.join(os.homedir(), "AppData", "Local"), "FolderX");
    if (process.platform === "darwin") return pathLib.join(os.homedir(), "Library", "Application Support", "FolderX");
    return pathLib.join(os.homedir(), ".folderx");
  }
  function readBridge() {
    try { return JSON.parse(fs.readFileSync(pathLib.join(dataDir(), "bridge.json"), "utf8")); } catch (e) { return null; }
  }
  function undoFile() {
    const key = (state.projectPath || state.project || "project").replace(/[^a-z0-9]+/gi, "_").slice(-120);
    return pathLib.join(dataDir(), "premiere_undo", key + ".json");
  }
  function readUndo() {
    try { return JSON.parse(fs.readFileSync(undoFile(), "utf8")); } catch (e) { return []; }
  }
  function writeUndo(stack) {
    const file = undoFile();
    fs.mkdirSync(pathLib.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify(stack.slice(-10)), "utf8");
  }

  // ------------------------------------------------------------ FolderX app (local server)
  function request(method, url, body, binary) {
    const b = state.bridge;
    if (!b) return Promise.reject(new Error("FolderX is not running"));
    const data = body ? Buffer.from(JSON.stringify(body), "utf8") : null;
    return new Promise((resolve, reject) => {
      const req = http.request({
        host: "127.0.0.1", port: b.port, path: url, method,
        headers: Object.assign({ "X-FolderX-Token": b.token }, data ? { "Content-Type": "application/json", "Content-Length": data.length } : {}),
        timeout: 60000,
      }, (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          const raw = Buffer.concat(chunks);
          if (binary) return res.statusCode === 200 ? resolve(raw) : reject(new Error("no image"));
          let json = {};
          try { json = JSON.parse(raw.toString("utf8") || "{}"); } catch (e) { return reject(new Error("FolderX sent a bad answer")); }
          if (res.statusCode >= 400) return reject(new Error(json.error || ("FolderX error " + res.statusCode)));
          resolve(json);
        });
      });
      req.on("timeout", () => req.destroy(new Error("FolderX took too long to answer")));
      req.on("error", reject);
      if (data) req.write(data);
      req.end();
    });
  }
  const api = (url, body) => request(body ? "POST" : "GET", url, body);

  async function connect() {
    const bridge = readBridge();
    if (!bridge) return setOnline(false);
    state.bridge = bridge;
    try {
      const job = await api("/api/job");
      setOnline(true, job);
    } catch (e) {
      setOnline(false);
    }
  }

  function setOnline(on, job) {
    const cameOnline = on && !state.online;
    state.online = on;
    if (cameOnline && typeof loadSettings === "function") setTimeout(loadSettings, 0);
    $("offline").style.display = on ? "none" : "block";
    document.querySelectorAll(".page").forEach((p) => (p.style.opacity = on ? "1" : ".35"));
    const busy = on && job && job.state === "running";
    $("dot").className = "dot" + (on ? (busy ? " busy" : " on") : "");
    $("statusText").textContent = !on ? "Not running"
      : busy ? (job.kind === "organize" ? "Organizing" : "Analyzing") + (job.percent != null ? " " + job.percent + "%" : "…")
      : "Connected" + (state.bridge && state.bridge.version ? " · v" + state.bridge.version : "");
  }

  function startFolderX() {
    const bridge = readBridge();
    let command = bridge && Array.isArray(bridge.launch) && bridge.launch.length ? bridge.launch : null;
    if (!command && IS_WIN) command = [pathLib.join(process.env.LOCALAPPDATA || "", "Programs", "FolderX", "FolderX.exe")];
    if (!command || !fs.existsSync(command[0])) {
      $("startNote").textContent = "Couldn't find FolderX. Open it from the Start menu once, then come back.";
      return;
    }
    try {
      const proc = child.spawn(command[0], command.slice(1), { detached: true, stdio: "ignore", windowsHide: true });
      proc.unref();
      $("startNote").textContent = "Starting FolderX…";
      let tries = 0;
      const timer = setInterval(async () => {
        tries++;
        await connect();
        if (state.online || tries > 30) { clearInterval(timer); $("startNote").textContent = state.online ? "" : "Still not answering. Is FolderX open?"; }
      }, 1000);
    } catch (e) {
      $("startNote").textContent = "Couldn't start FolderX: " + e.message;
    }
  }

  // ------------------------------------------------------------ Premiere (ExtendScript)
  function panelDir() {
    let p = decodeURIComponent(window.location.pathname);
    if (IS_WIN && /^\/[A-Za-z]:/.test(p)) p = p.slice(1);
    return pathLib.dirname(p);
  }
  function evalHost(code) {
    return new Promise((resolve) => window.__adobe_cep__.evalScript(code, resolve));
  }
  async function host(fn, arg) {
    if ((await evalHost("typeof FX")) !== "object") {
      const file = pathLib.join(panelDir(), "host", "folderx.jsx").replace(/\\/g, "/");
      await evalHost("$.evalFile(" + JSON.stringify(file) + ")");
    }
    const call = "FX." + fn + "(" + (arg === undefined ? "" : JSON.stringify(typeof arg === "string" ? arg : JSON.stringify(arg))) + ")";
    const raw = await evalHost(call);
    let data;
    try { data = JSON.parse(raw); } catch (e) { throw new Error(raw && raw !== "EvalScript error." ? raw : "Premiere didn't answer the panel"); }
    if (!data.ok) throw new Error(data.error || "Premiere error");
    return data;
  }

  // ------------------------------------------------------------ small UI helpers
  function show(id, text, kind) {
    const el = $(id);
    el.textContent = text || "";
    el.className = "msg" + (text ? " on" : "") + (kind ? " " + kind : "");
  }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function time(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0");
  }
  function ask(text, yesLabel) {
    return new Promise((resolve) => {
      $("askText").textContent = text;
      $("askYes").textContent = yesLabel || "Yes";
      $("askBox").classList.add("on");
      const done = (answer) => { $("askBox").classList.remove("on"); $("askYes").onclick = $("askNo").onclick = null; resolve(answer); };
      $("askYes").onclick = () => done(true);
      $("askNo").onclick = () => done(false);
    });
  }
  function busy(button, on, label) {
    if (on) { button.dataset.label = button.textContent; button.textContent = label || "Working…"; button.disabled = true; }
    else { button.textContent = button.dataset.label || button.textContent; button.disabled = false; }
  }
  const sameList = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);

  // ------------------------------------------------------------ Sort
  async function checkProject(keepMessage) {
    if (keepMessage !== true) show("sortMsg", "");
    if (!state.online) return show("sortMsg", "Start FolderX first.", "bad");
    const btn = $("checkBtn");
    busy(btn, true, "Checking project…");
    try {
      const listed = await host("listItems", $("optSelected").checked ? "true" : "");
      state.project = listed.project; state.projectPath = listed.projectPath;
      state.items = listed.items;
      if (!state.items.length) {
        $("planCard").style.display = "none"; $("pendingCard").style.display = "none";
        $("sortBtn").disabled = true;
        show("sortMsg", $("optSelected").checked ? "Select some clips in the Project panel first." : "This project has no clips yet.");
        return;
      }
      const lookup = await api("/api/premiere/lookup", { paths: state.items.map((i) => i.path) });
      buildPlan(lookup.items);
    } catch (e) {
      show("sortMsg", e.message, "bad");
    } finally {
      busy(btn, false);
      refreshUndo();
    }
  }

  // where things FolderX can't analyze go, so nothing is left lying around
  const IMG_EXT = /\.(png|jpe?g|webp|gif|bmp|tiff?|psd|ai|heic|svg|eps|exr|tga)$/i;
  const AUD_EXT = /\.(wav|mp3|aif|aiff|m4a|aac|flac|ogg|wma)$/i;
  const VID_EXT = /\.(mp4|mov|mxf|avi|mkv|m4v|mts|m2ts|wmv|webm|r3d|braw|crm|3gp|mpg|mpeg|dv|prores)$/i;
  function tidyBin(item, fx) {
    const name = item.name || "";
    if (item.isSequence) return ["00_Sequences"];
    if (item.isAdjustment || /^adjustment layer/i.test(name)) return ["05_Graphics", "Adjustment-Layers"];
    if (!item.path) {
      if (/(color matte|black video|transparent video|bars and tone|counting leader)/i.test(name)) return ["05_Graphics", "Mattes"];
      if (/(graphic|caption|title|text|subtitle)/i.test(name)) return ["05_Graphics", "Titles"];
      return ["09_Other"];
    }
    if (/\.(aep|aepx|aegraphic|mogrt)$/i.test(item.path)) return ["05_Graphics", "After-Effects"];
    if (item.offline || (fx && fx.offline)) return ["98_Offline"];
    if (IMG_EXT.test(item.path)) return ["09_Not-Analyzed", "Images"];
    if (AUD_EXT.test(item.path)) return ["09_Not-Analyzed", "Audio"];
    if (VID_EXT.test(item.path) || item.isMulticam) return ["09_Not-Analyzed", "Video"];
    return ["09_Other"];
  }

  function buildPlan(info) {
    const rename = $("optRename").checked, inside = $("optInside").checked, tidy = $("optTidy").checked;
    const plan = [], pending = [], offline = [];
    let sorted = 0, tidied = 0;
    const prefix = inside ? ["FolderX"] : [];
    state.items.forEach((item, i) => {
      const fx = item.path ? (info[i] || {}) : {};
      let bin, name = item.name, isTidy = false;
      if (fx.ready) {
        bin = prefix.concat(fx.category.split("/").filter(Boolean));
        if (rename && fx.new_filename) name = fx.new_filename;
      } else {
        if (item.path && (item.offline || fx.offline)) offline.push({ item, fx });
        else if (item.path && !/\.(aep|aepx|aegraphic|mogrt)$/i.test(item.path)) pending.push({ item, fx });
        if (!tidy) return;
        bin = prefix.concat(tidyBin(item, fx));
        isTidy = true;
      }
      if (sameList(item.binPath, bin) && item.name === name) { sorted++; return; }
      if (isTidy) tidied++;
      plan.push({ nodeId: item.nodeId, bin, name, fromBin: item.binPath, fromBinId: item.binId, oldName: item.name, tidy: isTidy });
    });
    state.plan = plan; state.pending = pending;

    $("planCard").style.display = "block";
    $("planChips").innerHTML =
      (plan.length || (!sorted && !pending.length) ? `<span class="chip good">${plan.length - tidied} ready to sort</span>` : "") +
      (tidied ? `<span class="chip" title="Sequences, graphics, offline and not-analyzed files, put in bins by type">${tidied} tidied by type</span>` : "") +
      (sorted ? `<span class="chip done">${sorted} already sorted</span>` : "") +
      (pending.length ? `<span class="chip warn">${pending.length} not analyzed</span>` : "") +
      (offline.length ? `<span class="chip" title="These files aren't on this PC (Premiere shows them as offline)">${offline.length} offline</span>` : "");
    $("planList").innerHTML = plan.slice(0, 400).map((p) =>
      `<div class="li"><div class="from">${esc(p.oldName)}</div>` +
      `<div class="to"><i>→</i> ${esc(p.bin.join(" / "))}${p.name !== p.oldName ? " / <b>" + esc(p.name) + "</b>" : ""}</div></div>`).join("") +
      (plan.length > 400 ? `<div class="li note">…and ${plan.length - 400} more</div>` : "") +
      (!plan.length ? `<div class="li note">Nothing to change.</div>` : "");
    $("sortBtn").disabled = !plan.length;
    $("sortBtn").textContent = plan.length ? `Sort ${plan.length} item${plan.length > 1 ? "s" : ""}` : "Sort clips";

    $("pendingCard").style.display = pending.length ? "block" : "none";
    state.pendingFiles = [...new Set(pending.map((p) => p.item.path))];
    state.offlineCount = offline.length;
    if (pending.length) {
      $("pendingText").innerHTML = `<b>${pending.length} clip${pending.length > 1 ? "s" : ""}</b> aren't analyzed by FolderX yet` +
        (tidy ? `, so they go to <b>09_Not-Analyzed</b> for now. Analyze them to sort them properly.` : `, so they stay where they are.`) +
        `<div class="note" style="margin-top:3px">FolderX will analyze only these ${state.pendingFiles.length} file${state.pendingFiles.length > 1 ? "s" : ""} from this project, nothing else in their folders.` +
        (offline.length ? ` ${offline.length} offline file${offline.length > 1 ? "s are" : " is"} skipped (not on this PC).` : "") + `</div>`;
    }
  }

  async function sortClips() {
    if (!state.plan.length) return;
    const n = state.plan.length;
    const yes = await ask(`Sort ${n} item${n > 1 ? "s" : ""} into bins${$("optRename").checked ? " and rename the analyzed clips" : ""}` +
      `${$("optClean").checked ? ", then delete bins that end up empty" : ""}? Files on your drive don't change, and you can undo.`, "Sort");
    if (!yes) return;
    const btn = $("sortBtn");
    busy(btn, true, "Sorting…");
    try {
      const steps = state.plan.map((p) => ({ nodeId: p.nodeId, bin: p.bin, name: p.name, fromBin: p.fromBin, fromBinId: p.fromBinId }));
      // whole project: every empty bin goes; only selected clips: only the bins they came from
      const clean = !$("optClean").checked ? false : $("optSelected").checked ? [...new Set(state.plan.map((p) => p.fromBinId))] : true;
      const result = await host("applySort", { steps, cleanBins: clean });
      if (result.undo && result.undo.items.length) {
        const stack = readUndo();
        stack.push(Object.assign({ at: new Date().toISOString() }, result.undo));
        writeUndo(stack);
      }
      show("sortMsg", `Sorted ${result.done} item${result.done === 1 ? "" : "s"}.` + (result.removedBins ? ` Removed ${result.removedBins} empty bin${result.removedBins === 1 ? "" : "s"}.` : "") + (result.errors.length ? ` ${result.errors.length} failed: ${result.errors[0]}` : ""), result.errors.length ? "bad" : "good");
    } catch (e) {
      show("sortMsg", e.message, "bad");
    } finally {
      busy(btn, false);
      await checkProject(true);
    }
  }

  function refreshUndo() {
    let stack = [];
    try { stack = readUndo(); } catch (e) {}
    $("undoBtn").disabled = !stack.length;
  }

  async function undoSort() {
    const stack = readUndo();
    const last = stack[stack.length - 1];
    if (!last) return;
    const yes = await ask(`Put ${last.items.length} clip${last.items.length > 1 ? "s" : ""} back in their old bins with their old names?`, "Undo");
    if (!yes) return;
    try {
      const result = await host("undoSort", last);
      stack.pop(); writeUndo(stack);
      show("sortMsg", `Restored ${result.done} clip${result.done === 1 ? "" : "s"}.`, "good");
    } catch (e) {
      show("sortMsg", e.message, "bad");
    }
    await checkProject(true);
  }

  async function analyzePending() {
    const files = state.pendingFiles || [];
    if (!files.length) return;
    const yes = await ask(`FolderX will analyze ${files.length} file${files.length > 1 ? "s" : ""} from this project. This can take a while. Start?`, "Analyze");
    if (!yes) return;
    try {
      const started = await api("/api/analyze", { files });
      if (started.missing) show("sortMsg", `${started.missing} file${started.missing > 1 ? "s" : ""} not on this PC, skipped.`);
      watchJob();
    } catch (e) {
      show("sortMsg", e.message, "bad");
    }
  }

  function watchJob() {
    clearInterval(state.polling);
    $("jobBar").style.display = "block"; $("stopBtn").style.display = "inline"; $("analyzeBtn").disabled = true;
    state.polling = setInterval(async () => {
      let job;
      try { job = await api("/api/job"); } catch (e) { return; }
      setOnline(true, job);
      $("jobFill").style.width = (job.percent || 0) + "%";
      $("jobText").textContent = job.message || "";
      if (job.state !== "running") {
        clearInterval(state.polling);
        state.polling = null;
        $("jobBar").style.display = "none"; $("stopBtn").style.display = "none"; $("analyzeBtn").disabled = false;
        $("jobText").textContent = job.state === "finished" ? "Analysis done." : (job.message || "");
        if (job.state === "finished") checkProject();
      }
    }, 1500);
  }

  // ------------------------------------------------------------ Analysis settings (shared with the app)
  const PRESET_NAME = { fast: "Fast", balanced: "Balanced", detailed: "Detailed" };
  const set = { data: null, preset: "balanced", rate: 0, timer: null };

  async function loadSettings() {
    if (!state.online) return;
    try { set.data = await api("/api/state"); } catch (e) { return; }
    const s = set.data.settings;
    const select = $("setModel");
    const models = (set.data.models || []).filter((m) => !/^bge|embed/i.test(m));
    if (s.vision_model && !models.includes(s.vision_model)) models.unshift(s.vision_model);
    select.innerHTML = models.map((m) => `<option ${m === s.vision_model ? "selected" : ""}>${esc(m)}</option>`).join("");
    set.preset = s.preset || "balanced";
    set.rate = +s.frames_per_minute || 0;
    showSettings();
  }
  function perMinute() {
    if (set.rate > 0) return set.rate;
    const p = set.data && set.data.presets && set.data.presets[set.preset];
    return p ? p.per_minute : 10;
  }
  function showSettings() {
    document.querySelectorAll("#setPreset button").forEach((b) => b.classList.toggle("on", !set.rate && b.dataset.p === set.preset));
    if (document.activeElement !== $("setRate")) $("setRate").value = +perMinute().toFixed(1);
    const spf = (set.data && set.data.settings.measured_seconds_per_frame) || 1.7;
    const minutes = perMinute() * spf;
    $("setEstimate").textContent = `≈ ${minutes < 90 ? Math.round(minutes) + " min" : (minutes / 60).toFixed(1) + " h"} of AI work per hour of busy footage`;
    const model = $("setModel").value || "";
    $("setSummary").textContent = "· " + model.replace(/-instruct$/, "") + " · " + (set.rate ? perMinute() + "/min" : PRESET_NAME[set.preset] || "");
  }
  function saveSettings(changes) {
    api("/api/settings", changes).catch((e) => show("sortMsg", e.message, "bad"));
  }
  $("setModel").onchange = () => { showSettings(); saveSettings({ vision_model: $("setModel").value }); };
  document.querySelectorAll("#setPreset button").forEach((b) => {
    b.onclick = () => { set.preset = b.dataset.p; set.rate = 0; showSettings(); saveSettings({ preset: set.preset, frames_per_minute: 0 }); };
  });
  $("setRate").oninput = () => {
    const v = parseFloat($("setRate").value);
    if (!(v > 0)) return;
    set.rate = Math.min(v, 600);
    showSettings();
    clearTimeout(set.timer);
    set.timer = setTimeout(() => saveSettings({ frames_per_minute: set.rate }), 400);
  };
  $("setRate").onblur = showSettings;
  window.addEventListener("focus", loadSettings);     // picks up changes made in the app window

  // ------------------------------------------------------------ Search
  async function runSearch() {
    const query = $("query").value.trim();
    if (!query) return;
    show("searchMsg", "");
    if (!state.online) return show("searchMsg", "Start FolderX first.", "bad");
    const btn = $("searchBtn");
    busy(btn, true, "…");
    $("results").innerHTML = "";
    try {
      const data = await api("/api/search", { query, kind: $("kind").value, limit: 12 });
      if (data.note) show("searchMsg", data.note);
      renderResults(data.results || []);
    } catch (e) {
      show("searchMsg", e.message, "bad");
    } finally {
      busy(btn, false);
    }
  }

  function renderResults(results) {
    const box = $("results");
    box.innerHTML = results.map((r, i) => {
      const said = r.kind === "speech";
      const range = r.end > r.start ? `${time(r.start)} – ${time(r.end)}` : "";
      const text = said ? `“${r.transcript || ""}”` : (r.description || r.clip_description || "");
      return `<div class="result" data-i="${i}" title="Open in the Source Monitor">
        <div class="thumb" id="th${i}">${said ? "Speech" : ""}</div>
        <div class="rinfo">
          <div class="rname">${esc(r.filename)}</div>
          <div class="rmeta"><span class="k ${said ? "" : "seen"}">${said ? "Said" : "Seen"}</span>${range ? " · " + range : ""}${r.folder_category ? " · " + esc(r.folder_category) : ""}</div>
          <div class="rtext">${esc(text)}</div>
        </div></div>`;
    }).join("");
    box.querySelectorAll(".result").forEach((el) => {
      el.onclick = () => openResult(results[Number(el.dataset.i)]);
    });
    results.forEach(async (r, i) => {
      if (!r.frame_id) return;
      try {
        const img = await request("GET", "/api/frame/" + r.frame_id, null, true);
        const el = $("th" + i);
        if (el) el.style.backgroundImage = `url(data:image/jpeg;base64,${img.toString("base64")})`;
      } catch (e) {}
    });
  }

  async function openResult(r) {
    const inside = $("optInside").checked;
    const category = (r.folder_category || "").split("/").filter(Boolean);
    const bin = (inside ? ["FolderX"] : []).concat(category);      // nothing known: project root
    try {
      const result = await host("openClip", {
        path: r.path, start: r.start || 0, end: r.end || 0, markInOut: $("optInOut").checked,
        bin,
        name: $("optRename").checked ? r.filename : "",
      });
      show("searchMsg", (result.imported ? "Imported and opened " : "Opened ") + result.name + (r.end > r.start && $("optInOut").checked ? ` with in/out at ${time(r.start)} – ${time(r.end)}.` : "."), "good");
    } catch (e) {
      show("searchMsg", e.message, "bad");
    }
  }

  async function importFolder() {
    try {
      const result = await host("importFolder");
      if (!result.cancelled) show("sortMsg", "Imported " + result.folder, "good");
    } catch (e) {
      show("sortMsg", e.message, "bad");
    }
  }

  // ------------------------------------------------------------ wire up
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.onclick = () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("on", t === tab));
      document.querySelectorAll(".page").forEach((p) => p.classList.toggle("on", p.id === tab.dataset.page));
    };
  });
  $("startBtn").onclick = startFolderX;
  $("checkBtn").onclick = () => checkProject();
  $("sortBtn").onclick = sortClips;
  $("undoBtn").onclick = undoSort;
  $("analyzeBtn").onclick = analyzePending;
  $("stopBtn").onclick = () => api("/api/stop", {}).catch(() => {});
  $("importBtn").onclick = importFolder;
  $("searchBtn").onclick = runSearch;
  $("query").addEventListener("keydown", (e) => { if (e.key === "Enter") runSearch(); });
  ["optRename", "optInside", "optTidy"].forEach((id) => $(id).addEventListener("change", () => { if (state.items.length) checkProject(); }));

  window.FX_PANEL = { state, api, host, ask, show, busy, esc, time, dataDir, pathLib, fs };

  connect().then(async () => {
    loadSettings();
    try { const p = await host("ping"); state.project = p.project; state.projectPath = p.path; } catch (e) {}
    refreshUndo();
    try { const job = state.online ? await api("/api/job") : null; if (job && job.state === "running") watchJob(); } catch (e) {}
  });
  setInterval(() => { if (!state.polling || !state.online) connect(); }, 5000);
})();
