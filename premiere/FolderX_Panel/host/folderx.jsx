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
    function pathKey(p) { return String(p || '').replace(/\//g, '\\').toLowerCase(); }

    // ------------------------------------------------------------ walking the project
    function walk(bin, binPath, binId, out) {
        for (var i = 0; i < bin.children.numItems; i++) {
            var item = bin.children[i];
            if (!item) continue;
            if (item.type === BIN) {
                walk(item, binPath.concat([item.name]), item.nodeId, out);
            } else if (item.type === CLIP || item.type === FILE) {
                var isSeq = false;
                try { isSeq = item.isSequence(); } catch (e) {}
                if (isSeq) continue;
                var media = '';
                try { media = item.getMediaPath(); } catch (e2) {}
                if (!media) continue;
                out.push({ nodeId: item.nodeId, name: item.name, path: media, binPath: binPath, binId: binId });
            }
        }
    }
    function allItems() {
        var out = [];
        var root = project().rootItem;
        walk(root, [], root.nodeId, out);
        return out;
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

    // ------------------------------------------------------------ public
    return {
        ping: function () {
            try { return ok({ project: app.project ? app.project.name : '', path: app.project ? app.project.path : '' }); }
            catch (e) { return fail(e); }
        },

        listItems: function (onlySelected) {
            try {
                var items = allItems();
                if (onlySelected) {
                    var ids = selectedIds(), picked = [];
                    for (var i = 0; i < items.length; i++) if (ids[items[i].nodeId]) picked.push(items[i]);
                    items = picked;
                }
                return ok({ items: items, project: app.project.name, projectPath: app.project.path });
            } catch (e) { return fail(e); }
        },

        /* plan: [{nodeId, bin:[names], name}] ; returns an undo record */
        applySort: function (planJson) {
            try {
                var plan = parse(planJson), map = indexItems(project().rootItem, {});
                var created = [], undo = [], done = 0, errors = [];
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
                return ok({ done: done, errors: errors, undo: { items: undo, createdBins: created } });
            } catch (e) { return fail(e); }
        },

        undoSort: function (undoJson) {
            try {
                var record = parse(undoJson), map = indexItems(project().rootItem, {});
                var done = 0, errors = [];
                for (var i = 0; i < record.items.length; i++) {
                    var it = record.items[i], item = map[it.nodeId];
                    if (!item) continue;
                    try {
                        var bin = map[it.binId];
                        var rootId = project().rootItem.nodeId;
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
