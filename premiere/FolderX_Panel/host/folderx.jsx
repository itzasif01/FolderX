/* FolderX panel - Premiere Pro side (ExtendScript).
   Only touches the Project panel: makes bins, moves clips between bins, renames clips
   inside the project. Never renames, moves or deletes files on disk. */

var FX = (function () {
    var BIN = 2, CLIP = 1, FILE = 4;

    // ------------------------------------------------------------ JSON (ExtendScript has none)
    function quote(s) {
        s = String(s);
        var out = '"';
        for (var i = 0; i < s.length; i++) {
            var c = s.charAt(i), code = s.charCodeAt(i);
            if (c === '"') out += '\\"';
            else if (c === '\\') out += '\\\\';
            else if (c === '\n') out += '\\n';
            else if (c === '\r') out += '\\r';
            else if (c === '\t') out += '\\t';
            else if (code < 32 || code > 126) {
                var h = code.toString(16);
                while (h.length < 4) h = '0' + h;
                out += '\\u' + h;
            } else out += c;
        }
        return out + '"';
    }
    function stringify(v) {
        if (v === null || v === undefined) return 'null';
        var t = typeof v;
        if (t === 'number') return isFinite(v) ? String(v) : 'null';
        if (t === 'boolean') return v ? 'true' : 'false';
        if (t === 'string') return quote(v);
        if (v instanceof Array) {
            var a = [];
            for (var i = 0; i < v.length; i++) a.push(stringify(v[i]));
            return '[' + a.join(',') + ']';
        }
        var parts = [];
        for (var k in v) if (v.hasOwnProperty(k)) parts.push(quote(k) + ':' + stringify(v[k]));
        return '{' + parts.join(',') + '}';
    }
    function parse(s) { return eval('(' + s + ')'); }
    function ok(data) { data = data || {}; data.ok = true; return stringify(data); }
    function fail(msg) { return stringify({ ok: false, error: String(msg) }); }

    function project() {
        if (!app.project || !app.project.rootItem) throw new Error('Open a Premiere project first.');
        return app.project;
    }
    function pathKey(p) {
        p = String(p || '').replace(/\//g, '\\');
        if (p.indexOf('\\\\?\\UNC\\') === 0) p = '\\\\' + p.substring(8);    // Windows long-path spelling
        else if (p.indexOf('\\\\?\\') === 0) p = p.substring(4);
        return p.toLowerCase();
    }

    // ------------------------------------------------------------ walking the project
    /* everything=true also lists sequences, adjustment layers, graphics and other items without a file,
       so "Sort project" can tidy the whole project, not only the analyzed clips */
    function walk(bin, binPath, binId, out, everything) {
        for (var i = 0; i < bin.children.numItems; i++) {
            var item = bin.children[i];
            if (!item) continue;
            if (item.type === BIN) {
                walk(item, binPath.concat([item.name]), item.nodeId, out, everything);
            } else if (item.type === CLIP || item.type === FILE) {
                var isSeq = false;
                try { isSeq = item.isSequence(); } catch (e) {}
                if (isSeq && !everything) continue;
                var media = '';
                try { media = item.getMediaPath(); } catch (e2) {}
                if (!media && !everything) continue;
                var entry = { nodeId: item.nodeId, name: item.name, path: isSeq ? '' : (media || ''), binPath: binPath, binId: binId };
                if (everything) {
                    entry.isSequence = isSeq;
                    try { entry.offline = !!item.isOffline(); } catch (e3) { entry.offline = false; }
                    try { entry.isAdjustment = !!(item.isAdjustmentLayer && item.isAdjustmentLayer()); } catch (e4) { entry.isAdjustment = false; }
                    try { entry.isMulticam = !!(item.isMulticamClip && item.isMulticamClip()); } catch (e5) { entry.isMulticam = false; }
                }
                out.push(entry);
            }
        }
    }
    function allItems(everything) {
        var out = [];
        var root = project().rootItem;
        walk(root, [], root.nodeId, out, !!everything);
        return out;
    }
    /* delete bins that are empty (deepest first); returns what was deleted so undo can rebuild it */
    function deleteEmptyBins(bin, parentId, only, deleted) {
        for (var i = bin.children.numItems - 1; i >= 0; i--) {
            var child = bin.children[i];
            if (child && child.type === BIN) deleteEmptyBins(child, bin.nodeId, only, deleted);
        }
        if (!parentId || bin.children.numItems !== 0) return;      // no parent = the project root
        if (only && !only[bin.nodeId]) return;
        var record = { nodeId: bin.nodeId, name: bin.name, parentId: parentId };
        try { bin.deleteBin(); deleted.push(record); } catch (e) {}
    }

    function indexItems(bin, map) {
        map[bin.nodeId] = bin;
        for (var i = 0; i < bin.children.numItems; i++) {
            var item = bin.children[i];
            if (!item) continue;
            map[item.nodeId] = item;
            if (item.type === BIN) indexItems(item, map);
        }
        return map;
    }
    function selectedIds() {
        var ids = {};
        try {
            var view = app.getCurrentProjectViewSelection ? app.getCurrentProjectViewSelection() : null;
            if (view) for (var i = 0; i < view.length; i++) ids[view[i].nodeId] = true;
        } catch (e) {}
        return ids;
    }
    function findChildBin(parent, name) {
        for (var i = 0; i < parent.children.numItems; i++) {
            var c = parent.children[i];
            if (c && c.type === BIN && c.name === name) return c;
        }
        return null;
    }
    function ensureBinPath(names, created) {
        var bin = project().rootItem;
        for (var i = 0; i < names.length; i++) {
            var next = findChildBin(bin, names[i]);
            if (!next) {
                bin.createBin(names[i]);
                next = findChildBin(bin, names[i]);
                if (!next) throw new Error('Could not make bin ' + names[i]);
                if (created) created.push(next.nodeId);
            }
            bin = next;
        }
        return bin;
    }


    // ------------------------------------------------------------ timeline (Name timeline tab)
    var TICKS = 254016000000;
    var SKIP_COMPONENTS = { 'Time Remapping': 1, 'Volume': 1, 'Channel Volume': 1, 'Panner': 1, 'Vector Motion': 1,
                            'Audio Clip Mixer': 1, 'Graphic Parameters': 1 };
    function secs(t) { try { return t.seconds; } catch (e) { return 0; } }
    function textFromValue(v) {
        var s = String(v || '');
        var m = s.match(/"textEditValue"\s*:\s*"((?:[^"\\]|\\.)*)"/);
        if (m) { try { return eval('"' + m[1] + '"'); } catch (e) { return m[1]; } }
        if (s.charAt(0) === '{' || s.length > 200) return '';
        return s;
    }
    function timeVarying(prop) { try { return prop.isTimeVarying(); } catch (e) { return false; } }
    function zoomWord(prop) {           // keyframed scale: in or out?
        try {
            var keys = prop.getKeys();
            if (keys && keys.length >= 2) {
                var a = Number(prop.getValueAtKey(keys[0])), b = Number(prop.getValueAtKey(keys[keys.length - 1]));
                if (b > a) return 'Zoom in';
                if (b < a) return 'Zoom out';
            }
        } catch (e) {}
        return 'Zoom';
    }
    function readComponents(clip, info) {
        var comps;
        try { comps = clip.components; } catch (e) { return; }
        if (!comps) return;
        for (var i = 0; i < comps.numItems; i++) {
            var comp = comps[i];
            if (!comp) continue;
            var dn = String(comp.displayName || ''), mn = String(comp.matchName || '');
            var tm = dn.match(/^Text \((.*)\)$/);
            if (tm) { info.text.push(tm[1]); continue; }
            if (/^Shape \(/.test(dn)) { info.shapes++; continue; }
            if (dn === 'Motion' || mn === 'AE.ADBE Motion') {
                for (var p = 0; p < comp.properties.numItems; p++) {
                    var prop = comp.properties[p], pn = prop.displayName;
                    if (!timeVarying(prop)) continue;
                    if (pn === 'Position') info.motion.push('Move');
                    else if (pn === 'Scale' || pn === 'Scale Width') info.motion.push(zoomWord(prop));
                    else if (pn === 'Rotation') info.motion.push('Rotate');
                }
                continue;
            }
            if (dn === 'Opacity' || mn === 'AE.ADBE Opacity') {
                for (var q = 0; q < comp.properties.numItems; q++)
                    if (comp.properties[q].displayName === 'Opacity' && timeVarying(comp.properties[q])) info.motion.push('Fade');
                continue;
            }
            if (dn === 'Time Remapping') {
                for (var r = 0; r < comp.properties.numItems; r++) if (timeVarying(comp.properties[r])) info.motion.push('Speed ramp');
                continue;
            }
            // text inside MOGRTs and older graphics; keyframed scale in effects (Transform) = a zoom
            for (var k = 0; k < comp.properties.numItems; k++) {
                var pr = comp.properties[k];
                if (pr && (pr.displayName === 'Scale' || pr.displayName === 'Uniform Scale') && timeVarying(pr)) info.motion.push(zoomWord(pr));
                if (pr && pr.displayName === 'Source Text') {
                    var txt = '';
                    try { txt = textFromValue(pr.getValue()); } catch (e2) {}
                    if (txt) info.text.push(txt);
                }
            }
            if (SKIP_COMPONENTS[dn]) continue;
            info.effects.push(dn);
        }
        try {
            if (clip.isMGT && clip.isMGT()) {
                info.isMGT = true;
                var mgt = clip.getMGTComponent();
                if (mgt) for (var m = 0; m < mgt.properties.numItems; m++) {
                    var mp = mgt.properties[m], val = '';
                    try { val = textFromValue(mp.getValue()); } catch (e3) {}
                    if (val && typeof val === 'string' && /[A-Za-z]/.test(val) && val.length < 200) info.text.push(val);
                }
            }
        } catch (e4) {}
    }
    function findSequence(projectItem) {
        var seqs = app.project.sequences;
        for (var i = 0; i < seqs.numSequences; i++) {
            try { if (seqs[i].projectItem.nodeId === projectItem.nodeId) return seqs[i]; } catch (e) {}
        }
        return null;
    }
    function clipInfo(clip, kind, trackIndex, deep) {
        var info = { nodeId: '', track: kind + trackIndex, trackType: kind, trackIndex: trackIndex, name: '',
                     start: secs(clip.start), end: secs(clip.end), inPoint: secs(clip.inPoint), outPoint: secs(clip.outPoint),
                     startTicks: '', media: '', projectName: '', isSequence: false, isAdjustment: false, isMGT: false,
                     text: [], effects: [], motion: [], shapes: 0, disabled: false };
        try { info.nodeId = clip.nodeId || ''; } catch (e) {}
        try { info.name = clip.name; } catch (e) {}
        try { info.startTicks = String(clip.start.ticks); } catch (e) {}
        try { info.disabled = !!clip.disabled; } catch (e) {}
        var pi = null;
        try { pi = clip.projectItem; } catch (e) {}
        if (pi) {
            try { info.projectName = pi.name; } catch (e) {}
            try { info.media = pi.getMediaPath() || ''; } catch (e) {}
            try { info.isSequence = !!pi.isSequence(); } catch (e) {}
            try { if (pi.isAdjustmentLayer) info.isAdjustment = !!pi.isAdjustmentLayer(); } catch (e) {}
        }
        if (kind === 'V') readComponents(clip, info);
        if (info.isSequence && deep && pi) {
            var seq = findSequence(pi);
            if (seq) {
                var inner = [];
                scanTracks(seq.videoTracks, 'V', inner, false);
                var audio = 0;
                try { for (var a = 0; a < seq.audioTracks.numTracks; a++) audio += seq.audioTracks[a].clips.numItems; } catch (e) {}
                info.nested = { name: seq.name, items: inner.slice(0, 40), audioClips: audio };
            }
        }
        return info;
    }
    function scanTracks(tracks, kind, out, deep) {
        for (var t = 0; t < tracks.numTracks; t++) {
            var track = tracks[t];
            for (var c = 0; c < track.clips.numItems; c++) {
                var clip = track.clips[c];
                if (clip) out.push(clipInfo(clip, kind, t + 1, deep));
            }
        }
    }
    function findClip(seq, it) {
        var tracks = it.trackType === 'A' ? seq.audioTracks : seq.videoTracks;
        var track = tracks[it.trackIndex - 1];
        if (!track) return null;
        var byTime = null;
        for (var c = 0; c < track.clips.numItems; c++) {
            var clip = track.clips[c];
            if (!clip) continue;
            try { if (it.nodeId && clip.nodeId === it.nodeId) return clip; } catch (e) {}
            try { if (String(clip.start.ticks) === it.startTicks) byTime = clip; } catch (e) {}
        }
        return byTime;
    }

    // ------------------------------------------------------------ public
    return {
        ping: function () {
            try { return ok({ project: app.project ? app.project.name : '', path: app.project ? app.project.path : '' }); }
            catch (e) { return fail(e); }
        },

        listItems: function (onlySelected) {
            try {
                var items = allItems(true);
                if (onlySelected) {
                    var ids = selectedIds(), picked = [];
                    for (var i = 0; i < items.length; i++) if (ids[items[i].nodeId]) picked.push(items[i]);
                    items = picked;
                }
                return ok({ items: items, project: app.project.name, projectPath: app.project.path });
            } catch (e) { return fail(e); }
        },

        /* plan: [{nodeId, bin:[names], name}] ; returns an undo record */
        /* plan: [steps] or {steps: [...], cleanBins: true | [binIds]} */
        applySort: function (planJson) {
            try {
                var parsed = parse(planJson), map = indexItems(project().rootItem, {});
                var plan = parsed instanceof Array ? parsed : (parsed.steps || []);
                var created = [], undo = [], done = 0, errors = [], deletedBins = [];
                for (var i = 0; i < plan.length; i++) {
                    var step = plan[i], item = map[step.nodeId];
                    if (!item) { errors.push('Not in project anymore: ' + step.nodeId); continue; }
                    try {
                        var before = { nodeId: item.nodeId, name: item.name, binPath: step.fromBin || [], binId: step.fromBinId || '' };
                        var target = ensureBinPath(step.bin, created);
                        if (step.fromBinId !== target.nodeId) item.moveBin(target);
                        if (step.name && item.name !== step.name) item.name = step.name;
                        undo.push(before);
                        done++;
                    } catch (e1) { errors.push(item.name + ': ' + e1); }
                }
                if (!(parsed instanceof Array) && parsed.cleanBins) {
                    var only = null;
                    if (parsed.cleanBins instanceof Array) { only = {}; for (var c = 0; c < parsed.cleanBins.length; c++) only[parsed.cleanBins[c]] = true; }
                    deleteEmptyBins(project().rootItem, null, only, deletedBins);
                }
                return ok({ done: done, errors: errors, removedBins: deletedBins.length,
                            undo: { items: undo, createdBins: created, deletedBins: deletedBins } });
            } catch (e) { return fail(e); }
        },

        undoSort: function (undoJson) {
            try {
                var record = parse(undoJson), root = project().rootItem, map = indexItems(root, {});
                var done = 0, errors = [];
                // first rebuild the old bins the sort deleted (parents before children)
                var rebuilt = {}, used = {}, gone = record.deletedBins || [];
                for (var d = gone.length - 1; d >= 0; d--) {
                    var g = gone[d];
                    var parent = rebuilt[g.parentId] || map[g.parentId] || root;
                    if (parent.type !== BIN && parent.nodeId !== root.nodeId) parent = root;
                    var nb = null;
                    try { nb = parent.createBin(g.name); } catch (e0) {}
                    if (!nb || !nb.nodeId) {
                        nb = null;
                        for (var k = parent.children.numItems - 1; k >= 0; k--) {
                            var ch = parent.children[k];
                            if (ch && ch.type === BIN && ch.name === g.name && !used[ch.nodeId]) { nb = ch; break; }
                        }
                    }
                    if (nb) { rebuilt[g.nodeId] = nb; used[nb.nodeId] = true; }
                }
                for (var i = 0; i < record.items.length; i++) {
                    var it = record.items[i], item = map[it.nodeId];
                    if (!item) continue;
                    try {
                        var bin = map[it.binId] || rebuilt[it.binId];
                        var rootId = root.nodeId;
                        if (!bin || (bin.type !== BIN && bin.nodeId !== rootId)) bin = ensureBinPath(it.binPath, null);
                        item.moveBin(bin);
                        if (item.name !== it.name) item.name = it.name;
                        done++;
                    } catch (e1) { errors.push(it.name + ': ' + e1); }
                }
                // remove bins FolderX made, deepest first, only when empty
                map = indexItems(project().rootItem, {});
                var removed = 0;
                for (var j = record.createdBins.length - 1; j >= 0; j--) {
                    var b = map[record.createdBins[j]];
                    try { if (b && b.children.numItems === 0) { b.deleteBin(); removed++; } } catch (e2) {}
                }
                return ok({ done: done, removedBins: removed, errors: errors });
            } catch (e) { return fail(e); }
        },

        /* open a clip in the Source Monitor with in/out set; imports it first if needed */
        openClip: function (argsJson) {
            try {
                var a = parse(argsJson), key = pathKey(a.path), item = null;
                var items = allItems(), map = indexItems(project().rootItem, {});
                for (var i = 0; i < items.length; i++) if (pathKey(items[i].path) === key) { item = map[items[i].nodeId]; break; }
                var imported = false;
                if (!item) {
                    var file = new File(a.path);
                    if (!file.exists) return fail('File not found: ' + a.path);
                    var bin = ensureBinPath(a.bin || ['FolderX'], null);
                    project().importFiles([file.fsName], true, bin, false);
                    items = allItems(); map = indexItems(project().rootItem, {});
                    for (var j = 0; j < items.length; j++) if (pathKey(items[j].path) === key) { item = map[items[j].nodeId]; break; }
                    if (!item) return fail('Premiere could not import ' + a.path);
                    if (a.name) item.name = a.name;
                    imported = true;
                }
                if (a.markInOut && a.end > a.start) {
                    try { item.setInPoint(a.start, 4); item.setOutPoint(a.end, 4); } catch (e3) {}
                }
                app.sourceMonitor.openProjectItem(item);
                return ok({ imported: imported, name: item.name });
            } catch (e) { return fail(e); }
        },

        readTimeline: function () {
            try {
                var seq = project().activeSequence;
                if (!seq) return fail('Open a sequence in the timeline first.');
                var fps = 0;
                try { fps = TICKS / Number(seq.timebase); } catch (e) {}
                var items = [];
                scanTracks(seq.videoTracks, 'V', items, true);
                scanTracks(seq.audioTracks, 'A', items, true);
                var end = 0;
                try { end = Number(seq.end) / TICKS; } catch (e) {}
                return ok({ sequence: seq.name, sequenceId: seq.sequenceID, fps: fps, end: end, items: items,
                            project: app.project.name, projectPath: app.project.path });
            } catch (e) { return fail(e); }
        },

        /* list: [{nodeId, trackType, trackIndex, startTicks, name}] */
        renameItems: function (argsJson) {
            try {
                var a = parse(argsJson), seq = project().activeSequence;
                if (!seq) return fail('Open the sequence first.');
                if (a.sequenceId && seq.sequenceID !== a.sequenceId) return fail('Switch back to the sequence "' + a.sequenceName + '" first.');
                var done = 0, errors = [];
                for (var i = 0; i < a.items.length; i++) {
                    var it = a.items[i], clip = findClip(seq, it);
                    if (!clip) { errors.push('Not found: ' + it.name); continue; }
                    try { clip.name = it.name; done++; } catch (e1) { errors.push(it.name + ': ' + e1); }
                }
                return ok({ done: done, errors: errors });
            } catch (e) { return fail(e); }
        },

        /* save what's on screen at one moment of the active sequence as a PNG (for the AI) */
        exportFrame: function (argsJson) {
            try {
                var a = parse(argsJson), seq = project().activeSequence;
                if (!seq) return fail('Open the sequence first.');
                app.enableQE();
                var qs = qe.project.getActiveSequence();
                var t = new Time();
                t.seconds = a.time;
                var settings = seq.getSettings();
                var tc = t.getFormatted(settings.videoFrameRate, settings.videoDisplayFormat);
                qs.exportFramePNG(tc, a.path);
                return ok({ timecode: tc });
            } catch (e) { return fail(e); }
        },

        importFolder: function () {
            try {
                var folder = Folder.selectDialog('Choose a folder FolderX organized');
                if (!folder) return ok({ cancelled: true });
                project().importFiles([folder.fsName], true, project().rootItem, false);
                return ok({ folder: folder.fsName });
            } catch (e) { return fail(e); }
        }
    };
})();
