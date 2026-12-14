
    // ---- Review layer (manifest `evidence:`) --------------------------------
    // The builder marks every number with its state, turns \dapper{} into chips
    // and puts doors on traced tables and figures; this draws the Evidence panel
    // from the #dapper-data block (the evidence-file objects this page needs).
    // dapperReviewPure holds the parts that need no DOM.
    const dapperReviewPure = (function () {
      const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
      const short = (s, n) => (s.length > n ? s.slice(0, n) + "…" : s);
      const plural = (n, one, many) => (n === 1 ? "1 " + one : n + " " + many);
      // Text helpers: they return text, and every caller escapes it with esc().
      const fmtBytes = (n) => (typeof n !== "number" || !isFinite(n) || n < 0 ? ""
        : n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? (n / 1e3).toFixed(1) + " kB" : n + " bytes");
      const num = (v) => (typeof v === "number" ? v.toLocaleString("en-US", { maximumFractionDigits: 4 }) : String(v));
      const cell = (selector) => {
        const m = /^cell=(\d+),(\d+)$/.exec(String(selector || "").trim());
        return m ? [Number(m[1]), Number(m[2])] : null;
      };
      // A file's place in a run: what wrote it, or what read it.
      function fileRole(O, h) {
        const f = O[h] || {};
        if (f.generated_by) return { role: "output", run: f.generated_by.run, port: f.generated_by.port };
        if (f.used_by && f.used_by.length) return { role: "input", run: f.used_by[0].run, port: f.used_by[0].port };
        return { role: "none" };
      }
      // The pipeline's graph as drawn: inputs of a File type only, the edges
      // between drawn nodes, and a layer per node (longest path from a source).
      function stepGraph(graph) {
        const g = graph || {};
        const nodes = (g.nodes || []).filter((n) => n.kind !== "input" || String(n.type || "").startsWith("File"));
        const ids = new Set(nodes.map((n) => n.id));
        const edges = (g.edges || []).filter((e) => ids.has(e[0]) && ids.has(e[1]));
        const parents = {};
        edges.forEach(([a, b]) => (parents[b] = parents[b] || []).push(a));
        const layer = {}, visiting = new Set();
        function depth(id) {
          if (layer[id] !== undefined) return layer[id];
          if (visiting.has(id)) return 0;
          visiting.add(id);
          const d = 1 + Math.max(-1, ...(parents[id] || []).map(depth));
          visiting.delete(id);
          return (layer[id] = d);
        }
        nodes.forEach((n) => depth(n.id));
        return { nodes, edges, layer };
      }
      // What leads to a node (forward=false) or follows from it (forward=true).
      function reach(edges, start, forward) {
        const keep = new Set([start]);
        let grew = true;
        while (grew) {
          grew = false;
          edges.forEach(([a, b]) => {
            const [from, to] = forward ? [a, b] : [b, a];
            if (keep.has(from) && !keep.has(to)) { keep.add(to); grew = true; }
          });
        }
        return keep;
      }
      // Rows by layer; each row ordered by where its parents sit, so edges cross little.
      function place(g, W, NH, GAP, PAD) {
        const rows = {};
        g.nodes.forEach((n) => (rows[g.layer[n.id]] = rows[g.layer[n.id]] || []).push(n));
        const pos = {};
        const layers = Object.keys(rows).map(Number).sort((a, b) => a - b);
        layers.forEach((l) => {
          const parentX = (n) => {
            const xs = g.edges.filter((e) => e[1] === n.id && pos[e[0]]).map((e) => pos[e[0]].x);
            return xs.length ? xs.reduce((s, x) => s + x, 0) / xs.length : W / 2;
          };
          const row = rows[l].slice().sort((a, b) => parentX(a) - parentX(b));
          row.forEach((n, i) => { pos[n.id] = { x: (W * (i + 0.5)) / row.length, y: PAD + NH / 2 + l * GAP }; });
        });
        const top = layers.length ? layers[layers.length - 1] : 0;
        return { pos, height: PAD * 2 + NH + top * GAP };
      }
      const SYM = { "+": "+", "-": "−", "*": "×", "/": "÷" };
      const OPNAME = { "+": "sum", "-": "difference", "*": "product", "/": "ratio", pct: "percentage" };
      const OPRULE = { "+": "operands added", "-": "first minus second", "*": "operands multiplied", "/": "first divided by second", pct: "100 × first ÷ second" };
      function formula(t, top) {
        if (t.k !== "op") return num(t.value);
        const s = t.op === "pct" ? "100 × " + formula(t.args[0]) + " ÷ " + formula(t.args[1])
                                 : t.args.map((a) => formula(a)).join(" " + SYM[t.op] + " ");
        return top ? s : "(" + s + ")";
      }
      const leaves = (t) => (t.k !== "op" ? [t] : t.args.flatMap(leaves));
      // The reference-list entry of a cited object (as the publication build writes it).
      function refBody(r, author, year) {
        return (author ? `<span class="bib-author">${esc(author)}</span>. ` : "") +
          `<span class="bib-title">${esc(r.title)}</span> DAPPER ${esc(r.kind)}, <code>${esc(r.id)}</code>` +
          (year ? ` (${esc(year)}).` : ".");
      }
      return { esc, short, plural, fmtBytes, num, cell, fileRole, stepGraph, reach, place, formula, leaves, refBody, OPNAME, OPRULE };
    })();

    (function () {
      const dataEl = document.getElementById("dapper-data");
      if (!dataEl) return;
      const P = dapperReviewPure;
      const { esc, short, plural, fmtBytes, num } = P;
      const D = JSON.parse(dataEl.textContent);
      const O = D.objects || {};
      const layoutEl = document.querySelector(".layout");
      const panelEl = document.getElementById("provenance-panel");
      const body = document.getElementById("prov-body");
      const titleEl = panelEl.querySelector(".prov-title");
      const side = document.querySelector(".ev-side");
      const obj = (h) => (h && O[h]) || null;
      document.body.dataset.mode = "review";

      // ---- the Numbers legend: a row, clicked, brings its numbers forward ----
      side.querySelectorAll("[data-focus]").forEach((b) => b.addEventListener("click", () => {
        const on = document.body.dataset.focus === b.dataset.focus;
        if (on) delete document.body.dataset.focus; else document.body.dataset.focus = b.dataset.focus;
        side.querySelectorAll("[data-focus]").forEach((x) => x.setAttribute("aria-pressed", String(!on && x === b)));
      }));
      // ---- the block stays in view at the foot of the Contents column --------
      // (CSS: sticky, bottom 0; the contents links scroll behind it). It only
      // ever sticks when the column scrolls, so a short page looks as before.
      // In a short window it must not cover the contents: taller than 40% of
      // the column, the summary lines hide; still taller than 60%, it stops
      // sticking and sits after the contents again.
      const tocEl = side.closest ? side.closest(".toc") : null;
      function markStuck() {
        if (!tocEl) return;
        const stuck = !side.classList.contains("ev-flow") && tocEl.scrollTop + tocEl.clientHeight < tocEl.scrollHeight - 1;
        side.classList.toggle("ev-stuck", stuck);
      }
      function fitSide() {
        if (!tocEl) return;
        side.classList.remove("ev-compact", "ev-flow");
        const h = tocEl.clientHeight;
        if (tocEl.scrollHeight > h + 1) {
          if (side.offsetHeight > 0.4 * h) side.classList.add("ev-compact");
          if (side.offsetHeight > 0.6 * h) side.classList.add("ev-flow");
        }
        markStuck();
      }
      if (tocEl) {
        tocEl.addEventListener("scroll", markStuck, { passive: true });
        window.addEventListener("resize", fitSide);
        fitSide();
      }
      const citedOnPage = new Set();
      document.querySelectorAll(".var[data-handle], .dapper-chip[data-kind='claim']").forEach((el) => citedOnPage.add(el.dataset.handle));

      // ---- the View switch: what \dapper{} becomes in a publication ----------
      const chips = Array.from(document.querySelectorAll(".dapper-chip"));
      let madeRefs = null;
      function setMode(mode) {
        document.body.dataset.mode = mode;
        side.querySelectorAll("[data-view]").forEach((b) => b.setAttribute("aria-pressed", String((b.dataset.view === "review") === (mode === "review"))));
        if (mode !== "review") { delete document.body.dataset.focus; side.querySelectorAll("[data-focus]").forEach((x) => x.setAttribute("aria-pressed", "false")); }
        document.querySelectorAll("li.dapper-ref").forEach((li) => li.remove());
        if (madeRefs) { madeRefs.remove(); madeRefs = null; }
        chips.forEach((c) => { c.textContent = c.dataset.kind; c.setAttribute("href", "#"); });
        if (mode !== "review") closePanel();
        if (mode !== "refs" || !chips.length) return;
        let refList = document.querySelector("ol.references");
        if (!refList) {
          madeRefs = document.createElement("section");
          madeRefs.className = "paper-section";
          madeRefs.innerHTML = '<h1>References</h1><ol class="references"></ol>';
          document.querySelector("main").appendChild(madeRefs);
          refList = madeRefs.querySelector("ol");
        }
        let n = refList.querySelectorAll("li").length;
        const seen = {};
        chips.forEach((c) => {
          const h = c.dataset.handle;
          if (!seen[h]) {
            n += 1; seen[h] = n;
            const r = (D.references || {})[h] || { title: h, kind: c.dataset.kind, id: "" };
            const li = document.createElement("li");
            li.className = "dapper-ref"; li.id = "ref-dapper-" + n; li.value = n;
            li.innerHTML = `<span class="bib-number">[${n}]</span><span class="bib-body">${P.refBody(r, D.author, D.year)}</span>`;
            refList.appendChild(li);
          }
          c.textContent = seen[h]; c.setAttribute("href", "#ref-dapper-" + seen[h]);
        });
      }
      const inRefs = side.querySelector("#dapper-in-refs");
      const publication = () => (inRefs.checked ? "refs" : "drop");
      side.querySelectorAll("[data-view]").forEach((b) => b.addEventListener("click", () => { setMode(b.dataset.view === "review" ? "review" : publication()); fitSide(); }));
      inRefs.addEventListener("change", () => { if (document.body.dataset.mode !== "review") setMode(publication()); });

      // ---- panel pieces -------------------------------------------------------
      let active = null, traceView = "run", current = null;
      const arrow = '<div class="prov-arrow">&#8595;</div>';
      const head = (kind, handle) => `<div class="ev-kind">${esc(kind)}</div><div class="ev-handle">${esc(handle)}</div>`;
      const link = (h, text, extra) => (obj(h) ? `<a class="ev-link" data-handle="${esc(h)}"${extra || ""}>${esc(text)}</a>` : esc(text));
      const nameOf = (h) => { const o = obj(h); return (o && (o.name || o.label)) || h; };
      const runName = (r, h) => r.name || (r.run ? "Run " + r.run : h);
      const scoreName = (c) => ((c.scores || [])[0] || {}).name;
      const sameFile = (a, b) => a === b || (obj(a) && obj(b) && obj(a).sha256 && obj(a).sha256 === obj(b).sha256);
      const claims = () => Object.keys(O).filter((h) => O[h].kind === "claim");
      const claimFiles = (c) => (c.derived_from || []).concat(...(c.scores || []).map((s) => (s.located || []).map((l) => l.file)));
      const claimLinks = (list) => list.map((h) => link(h, scoreName(O[h]) || "a statement")).join(", ");
      const runOfFile = (h) => (h ? P.fileRole(O, h).run : undefined);

      function fileLine(h) {
        const f = obj(h);
        if (!f) return `<li><span class="name">${esc(h)}</span></li>`;
        const loc = (f.locations || []).map((l) => `<code>${esc(l)}</code>`).join(" ");
        const tag = f.committed ? '<span class="ev-tag git">in the repo</span>' : '<span class="ev-tag nogit">pointer only</span>';
        const meta = [esc(fmtBytes(f.size)), f.sha256 ? `sha256 <code>${esc(String(f.sha256).slice(0, 12))}…</code>` : ""].filter(Boolean).join(" · ");
        const origin = !f.generated_by && f.used_by ? '<div class="meta">No recorded run produced this file.</div>' : "";
        return `<li><span class="name">${esc(f.name || h)}</span>${tag}` + (meta ? `<div class="meta">${meta}</div>` : "") +
          (loc ? `<div class="meta">${loc}</div>` : "") + origin + "</li>";
      }
      const names = (list) => "<ul>" + list.map((h) => `<li>${esc(nameOf(h))}</li>`).join("") + "</ul>";
      const ioFiles = (r, key) => (r[key] || []).map((x) => x.file);
      function runNode(r, h) {
        return `<div class="prov-node command"><span class="prov-label">workflow run</span>${esc(r.workflow || r.command || "")}` +
          `${r.workflow || r.command ? "<br>" : ""}${esc(r.run || runName(r, h))}</div>`;
      }
      function locatedText(loc) {
        const rc = P.cell(loc.selector);
        return rc ? `row ${rc[0]}, column ${rc[1]}` : esc(loc.selector || "");
      }
      // The run seen from its ends: what went in, what came out.
      function runGraph(o) {
        const fileH = o.file, f = obj(fileH);
        const role = fileH ? P.fileRole(O, fileH) : { role: "none" };
        const runH = o.run || role.run, r = obj(runH);
        const loc = o.score ? (o.score.located || []).find((l) => sameFile(l.file, fileH)) || (o.score.located || [])[0] : null;
        let g = '<div class="prov-graph">';
        const variable = () => (loc ? arrow + `<div class="prov-node output"><span class="prov-label">variable</span>` +
          `<span class="prov-output-name">${esc(o.score.name || "")}</span><span class="prov-output-value">${esc(loc.text !== undefined ? loc.text : o.score.value)}</span></div>` : "");
        if (r && role.role === "input" && !o.run) {
          g += `<div class="prov-node output"><span class="prov-label">this file${role.port ? " · port " + esc(role.port) : ""}</span><span class="prov-output-name">${esc(nameOf(fileH))}</span></div>` +
            arrow + runNode(r, runH) + arrow + `<div class="prov-node inputs"><span class="prov-label">outputs</span>${names(ioFiles(r, "outputs"))}</div>`;
        } else if (r) {
          const ins = ioFiles(r, "inputs");
          if (ins.length) g += `<div class="prov-node inputs"><span class="prov-label">inputs</span>${names(ins)}</div>` + arrow;
          g += runNode(r, runH) + arrow;
          if (f) {
            const port = role.port ? " · port " + esc(role.port) : "";
            g += loc ? `<div class="prov-node inputs"><span class="prov-label">output file${port}</span><ul><li>${esc(nameOf(fileH))}, ${locatedText(loc)}</li></ul></div>` + variable()
                     : `<div class="prov-node output"><span class="prov-label">output file${port}</span><span class="prov-output-name">${esc(nameOf(fileH))}</span></div>`;
          } else {
            g += `<div class="prov-node output"><span class="prov-label">outputs</span>${names(ioFiles(r, "outputs"))}</div>`;
          }
        } else if (f) {
          g += loc ? `<div class="prov-node inputs"><span class="prov-label">file</span><ul><li>${esc(nameOf(fileH))}, ${locatedText(loc)}</li></ul></div>` + variable()
                   : `<div class="prov-node inputs"><span class="prov-label">file</span><ul><li>${esc(nameOf(fileH))}</li></ul></div>`;
          g += '</div><p class="ev-note">No recorded run wrote this file.</p>';
          return g;
        } else {
          return "";
        }
        return g + "</div>";
      }
      function stepsGraph(p, focus) {
        const g = P.stepGraph(p && p.graph);
        if (!g.nodes.length) return '<p class="ev-note">The evidence file has no steps for this pipeline: its workflow file is not in the repository.</p>';
        if (focus && !g.nodes.some((n) => n.id === focus.node)) focus = null;
        const NW = 88, NH = 26, GAP = 54, PAD = 14;
        const widest = Math.max(1, ...Object.values(g.nodes.reduce((m, n) => ((m[g.layer[n.id]] = (m[g.layer[n.id]] || 0) + 1), m), {})));
        const W = Math.max(340, widest * (NW + 16));
        const keep = focus ? P.reach(g.edges, focus.node, focus.forward) : new Set(g.nodes.map((n) => n.id));
        const { pos, height } = P.place(g, W, NH, GAP, PAD);
        const fill = { input: ["#dbeafe", "#3b82f6"], step: ["#fef3c7", "#d97706"], output: ["#dcfce7", "#16a34a"] };
        let s = `<svg class="ev-graph" viewBox="0 0 ${W} ${height}" role="img" aria-label="Workflow steps">` +
          '<defs><marker id="ev-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 L8 4 L0 8 z" fill="#64748b"/></marker></defs>';
        g.edges.forEach(([a, b]) => {
          const on = keep.has(a) && keep.has(b);
          s += `<line x1="${pos[a].x}" y1="${pos[a].y + NH / 2}" x2="${pos[b].x}" y2="${pos[b].y - NH / 2 - 2}" stroke="#64748b" stroke-width="${on ? 1.6 : 1}" opacity="${on ? 1 : 0.25}" marker-end="url(#ev-arrow)"/>`;
        });
        g.nodes.forEach((n) => {
          const [bg, st] = Object.prototype.hasOwnProperty.call(fill, n.kind) ? fill[n.kind] : fill.step, on = keep.has(n.id), p0 = pos[n.id];
          const hot = focus && n.id === focus.node;
          s += `<g opacity="${on ? 1 : 0.3}"><title>${esc(n.run || n.type || n.label)}</title><rect x="${p0.x - NW / 2}" y="${p0.y - NH / 2}" width="${NW}" height="${NH}" rx="${n.kind === "step" ? 13 : 4}" fill="${bg}" stroke="${st}" stroke-width="${hot ? 2.2 : 1}"/>` +
            `<text x="${p0.x}" y="${p0.y + 3.5}" text-anchor="middle" fill="#0f172a">${esc(short(String(n.label), 14))}</text></g>`;
        });
        const note = !focus ? "Rounded boxes are steps."
          : focus.forward ? "Rounded boxes are steps; everything that follows from this input is at full strength."
          : "Rounded boxes are steps; the path to this output is at full strength.";
        return s + "</svg>" + `<p class="ev-note">Steps are read from the workflow file. ${note}</p>`;
      }
      function traceSection(o) {
        const role = o.file ? P.fileRole(O, o.file) : { role: "none" };
        const runH = o.run || role.run, r = obj(runH);
        const p = r ? obj(r.pipeline) : null;
        const run = runGraph(o);
        if (!run) return "";
        const canSteps = !!(p && p.graph);
        const view = canSteps ? traceView : "run";
        const focus = o.run || !role.port ? null : role.role === "input" ? { node: "in:" + role.port, forward: true } : { node: "out:" + role.port, forward: false };
        return '<div class="ev-h"><span>Trace</span>' + (canSteps ? '<span class="seg">' +
          `<button type="button" data-trace="run" aria-pressed="${view === "run"}">Run</button>` +
          `<button type="button" data-trace="steps" aria-pressed="${view === "steps"}">Steps</button></span>` : "") + "</div>" +
          (view === "run" ? run : stepsGraph(p, focus));
      }
      function dataSection(files, runH) {
        const r = obj(runH);
        const all = Array.from(new Set(files.concat(r ? ioFiles(r, "inputs") : []))).filter(Boolean);
        if (!all.length) return "";
        return '<div class="ev-h"><span>Data</span></div><ul class="ev-list">' + all.map(fileLine).join("") + "</ul>" +
          '<p class="ev-note">Locations are what the records declare. Whether the bytes are on your machine is a command-line check, so this page reads the same everywhere.</p>';
      }
      function recordSection(id, runH) {
        const r = obj(runH);
        let s = "";
        if (id) s += `<dt>id</dt><dd><code>${esc(id)}</code></dd>`;
        if (r) {
          s += `<dt>run</dt><dd>${link(runH, r.run || runName(r, runH))}</dd>`;
          if (r.code_version) s += `<dt>code</dt><dd><code>${esc(String(r.code_version).slice(0, 12))}</code></dd>`;
          (r.containers || []).forEach((c) => { s += `<dt>container</dt><dd><code title="${esc(c)}">${esc(short(String(c), 34))}</code></dd>`; });
          if (r.runner) s += `<dt>runner</dt><dd>${esc([r.runner.name, r.runner.version].filter(Boolean).join(" "))}</dd>`;
          if (r.parameters && Object.keys(r.parameters).length) s += `<dt>parameters</dt><dd>${esc(Object.entries(r.parameters).map(([k, v]) => `${k}=${v}`).join(", "))}</dd>`;
          if (r.reproduced) s += `<dt>repeat runs</dt><dd>${esc(r.reproduced.runs)}, ${r.reproduced.identical ? "byte-identical" : "different"}</dd>`;
        }
        return s ? '<div class="ev-h"><span>Record</span></div><dl class="ev-kv">' + s + "</dl>" : "";
      }
      // highlight, in the printed tables, the cells the given scores were read from
      function locate(scores) {
        document.querySelectorAll(".cell-located").forEach((td) => td.classList.remove("cell-located"));
        (scores || []).forEach((score) => {
          ((score && score.located) || []).forEach((loc) => {
            const rc = P.cell(loc.selector);
            if (!rc) return;
            document.querySelectorAll("table.md-table[data-file]").forEach((t) => {
              if (!sameFile(t.dataset.file, loc.file)) return;
              const row = t.querySelectorAll("tr")[rc[0] - 1];
              const td = row && row.children[rc[1] - 1];
              if (td) td.classList.add("cell-located");
            });
          });
        });
      }

      // where an imported number is declared: its manifest (`origin`), one quiet line
      function declared(el) {
        let p = null;
        try { p = el && el.dataset && el.dataset.provenance ? JSON.parse(el.dataset.provenance) : null; } catch (err) { p = null; }
        return p && p.origin ? `<p class="ev-note ev-declared">Declared in <code>${esc(p.origin)}</code>.</p>` : "";
      }

      // ---- one panel per kind of object ---------------------------------------
      function showClaim(h, wanted, el) {
        const c = obj(h);
        const score = (c.scores || []).find((s) => s.name === wanted) || (c.scores || [])[0] || null;
        const loc = score && (score.located || [])[0];
        const fileH = loc ? loc.file : (c.derived_from || [])[0];
        const acc = obj(c.account);
        const runH = runOfFile(fileH);
        body.innerHTML = head("Claim", h) + `<p class="ev-statement">${esc(c.statement || c.proposition || "")}</p>` +
          (score && score.value !== undefined ? `<div><span class="ev-value">${esc(num(score.value))}</span><span class="ev-unit">${esc(score.unit || "")}</span></div>` : "") +
          (loc ? '<span class="ev-state traced">● Traced: read from a recorded file</span>'
            : (c.derived_from || []).length ? '<span class="ev-state traced">● Rests on recorded files; no number of its own</span>'
            : '<span class="ev-state asserted">○ No recorded file behind it</span>') +
          (score && score.interpretation ? `<p class="ev-note">${esc(score.interpretation)}</p>` : "") +
          (c.account ? `<p class="ev-note">Part of account ${link(c.account, (acc && acc.name) || c.account)}.</p>` : "") +
          declared(el) + traceSection({ file: fileH, score }) + dataSection(c.derived_from || [], runH) + recordSection(c.id, runH);
        locate(score ? [score] : null);
      }
      function showFile(h, what) {
        const f = obj(h);
        const role = P.fileRole(O, h);
        const kind = what === "figure" ? "Figure" : what === "table" ? "Table" : role.role === "input" ? "Input file" : "File";
        const uses = claims().filter((k) => claimFiles(O[k]).some((x) => sameFile(x, h)));
        let rests;
        if (uses.length) rests = `<p class="ev-note">${uses.length === 1 ? "1 claim rests" : uses.length + " claims rest"} on this file: ${claimLinks(uses)}.</p>`;
        else if (role.role === "input") {
          const outs = obj(role.run) ? ioFiles(obj(role.run), "outputs") : [];
          const carried = claims().filter((k) => claimFiles(O[k]).some((x) => outs.some((o) => sameFile(x, o))));
          rests = `<p class="ev-note">No claim reads this file directly. It is the input of a run whose outputs carry ${plural(carried.length, "claim", "claims")}.</p>`;
        } else rests = '<p class="ev-note">No claim on this page reads this file directly.</p>';
        body.innerHTML = head(kind, h) +
          (role.role === "output" ? '<span class="ev-state traced">● Traced: output of a recorded run</span>'
            : role.role === "input" ? '<span class="ev-state asserted">○ Input: no recorded run produced it</span>'
            : '<span class="ev-state asserted">○ No recorded run wrote or read it</span>') +
          (f.description ? `<p class="ev-note">${esc(f.description)}</p>` : "") +
          rests + traceSection({ file: h }) + dataSection([h], role.run) + recordSection(f.id, role.run);
        locate(null);
      }
      function showRun(h) {
        const r = obj(h);
        const p = obj(r.pipeline);
        const rep = r.reproduced;
        body.innerHTML = head("Workflow run", h) + `<p class="ev-statement">${esc(runName(r, h))}</p>` +
          (rep ? `<span class="ev-state traced">● ${esc(plural(rep.runs, "run", "runs"))}, ${rep.identical ? "byte-identical outputs" : "different outputs"}</span>`
            : r.record ? '<span class="ev-state traced">● Recorded run</span>' : '<span class="ev-state asserted">○ No run record matches this run</span>') +
          (p ? `<p class="ev-note">One run of pipeline ${link(r.pipeline, p.name || r.pipeline)}. Only the ends of a run are recorded; the steps are read from the workflow file.</p>` : "") +
          (r.command ? `<p class="ev-note"><code>${esc(r.command)}</code></p>` : "") +
          traceSection({ run: h }) + dataSection(ioFiles(r, "outputs"), h) + recordSection(r.id, h);
        locate(null);
      }
      function showPipeline(h) {
        const p = obj(h);
        const steps = ((p.graph && p.graph.nodes) || []).filter((n) => n.kind === "step").map((n) => n.label);
        const runs = Object.keys(O).filter((k) => O[k].kind === "run" && O[k].pipeline === h);
        const def = obj(p.definition);
        const origin = p.origin === "AUTHORS" ? "the authors" : p.origin ? String(p.origin).toLowerCase().replace(/_/g, " ") : "";
        let rec = `<dt>id</dt><dd><code>${esc(p.id)}</code></dd>`;
        if (p.language) rec += `<dt>language</dt><dd>${esc([p.language, p.language_version].filter(Boolean).join(" "))}</dd>`;
        if (p.code_version) rec += `<dt>code</dt><dd><code>${esc(String(p.code_version).slice(0, 12))}</code></dd>`;
        if (origin) rec += `<dt>written by</dt><dd>${esc(origin)}</dd>`;
        if (p.validated_with) rec += `<dt>validated with</dt><dd>${esc(p.validated_with)}</dd>`;
        if (def && def.locations) rec += `<dt>file</dt><dd><code>${esc(def.locations[0])}</code></dd>`;
        body.innerHTML = head("Pipeline", h) + `<p class="ev-statement">${esc(p.name || h)}</p>` +
          `<p class="ev-note">${steps.length ? `${plural(steps.length, "step", "steps")}: ${steps.map(esc).join(", ")}. ` : ""}` +
          `${plural(runs.length, "recorded run", "recorded runs")} on this page${runs.length ? ": " + runs.map((k) => link(k, O[k].run || runName(O[k], k))).join(", ") : ""}.</p>` +
          '<div class="ev-h"><span>Steps</span></div>' + stepsGraph(p, null) +
          (p.definition ? '<div class="ev-h"><span>Definition</span></div><ul class="ev-list">' + fileLine(p.definition) + "</ul>" : "") +
          '<div class="ev-h"><span>Record</span></div><dl class="ev-kv">' + rec + "</dl>";
        locate(null);
      }
      function showAccount(h) {
        const a = obj(h);
        body.innerHTML = head("Scientific account", h) + `<p class="ev-statement">${esc(a.name || h)}</p>` +
          (a.context ? `<p class="ev-note">${esc(a.context)}</p>` : "") +
          '<div class="ev-h"><span>Claims</span></div><ul class="ev-list">' +
          (a.claims || []).map((k) => {
            const c = obj(k) || {};
            const cited = citedOnPage.has(k);
            const label = scoreName(c) || "statement";
            return `<li>${obj(k) ? `<a class="ev-link name" data-handle="${esc(k)}">${esc(label)}</a>` : esc(label)}` +
              `<span class="ev-tag ${cited ? "git" : "nogit"}">${cited ? "cited on this page" : "not cited"}</span>` +
              `<div class="meta">${esc(c.proposition || c.statement || k)}</div></li>`;
          }).join("") + "</ul>" + recordSection(a.id, null) +
          (a.account_kind ? `<p class="ev-note">Kind of account: ${esc(String(a.account_kind).toLowerCase())}.</p>` : "");
        locate(null);
      }
      function showOther(h) {
        const o = obj(h);
        if (!o) {
          body.innerHTML = head("Object", h) + '<p class="ev-note">Not among the evidence objects this page carries.</p>';
          locate(null);
          return;
        }
        body.innerHTML = head(String(o.kind || "object").replace(/-/g, " "), h) +
          (o.label ? `<p class="ev-statement">${esc(o.label)}</p>` : "") +
          '<div class="ev-h"><span>Record</span></div><dl class="ev-kv">' +
          `<dt>kind</dt><dd>${esc(o.kind || "")}</dd><dt>handle</dt><dd><code>${esc(h)}</code></dd>` +
          `<dt>id</dt><dd><code>${esc(o.id || "")}</code></dd>` + (o.label ? `<dt>label</dt><dd>${esc(o.label)}</dd>` : "") + "</dl>";
        locate(null);
      }

      // ---- numbers: computed, typed by hand, with a provenance note -----------
      function operand(t) {
        if (t.k === "const") return `<li><span class="num">${esc(num(t.value))}</span><span class="ev-tag nogit">constant</span></li>`;
        if (t.k === "var") {
          const tag = t.handle ? '<span class="ev-tag git">traced</span>'
            : t.source === "external_data" ? '<span class="ev-tag nogit">from a data file</span>'
            : t.state === "described" ? '<span class="ev-tag nogit">with a provenance note</span>'
            : '<span class="ev-tag hand">typed by hand</span>';
          return `<li>${t.handle ? link(t.handle, t.name, ` data-score="${esc(t.name)}"`) : esc(t.name)}<span class="num">${esc(num(t.value))}</span>${tag}</li>`;
        }
        return `<li>${esc(P.OPNAME[t.op] || t.op)}<span class="num">= ${esc(num(t.value))}</span><span class="rule">${esc(P.OPRULE[t.op] || "")}</span><ul>${t.args.map(operand).join("")}</ul></li>`;
      }
      function showDerived(el) {
        const key = el.dataset.var, fmt = el.dataset.fmt || "", shown = el.textContent;
        const d = (D.derivations || {})[key] || { expr: key.slice(3).trim(), state: el.dataset.state };
        const t = d.tree;
        const label = "{{op: " + d.expr + (fmt ? " :" + fmt : "") + "}}";
        const vars = t ? P.leaves(t).filter((x) => x.k === "var") : [];
        const scores = vars.filter((x) => x.handle && obj(x.handle)).map((x) => (obj(x.handle).scores || []).find((s) => s.name === x.name)).filter(Boolean);
        const files = Array.from(new Set([].concat(...scores.map((s) => (s.located || []).map((l) => l.file)))));
        const badge = d.state === "derived" ? '<span class="ev-state derived">◐ Computed from traced numbers</span>'
          : vars.some((x) => x.state === "asserted") || !t ? '<span class="ev-state derived-open">◐ Computed from a number typed by hand</span>'
          : '<span class="ev-state derived-open">◐ Computed from a number with only a provenance note</span>';
        let html = head("Computed number", label) + `<div><span class="ev-value">${esc(shown)}</span></div>` + badge;
        if (t) {
          html += `<p class="ev-formula">${esc(P.formula(t, true))} = ${esc(num(t.value))}</p>` +
            '<p class="ev-note">Computed when the page is built. It has no claim of its own; it is as well traced as its least traced operand.</p>' +
            '<div class="ev-h"><span>Computation</span></div><div class="prov-graph">' +
            `<div class="prov-node inputs"><span class="prov-label">operands, in order</span><ol class="ev-operands">${t.k === "op" ? t.args.map(operand).join("") : operand(t)}</ol></div>` + arrow +
            (t.k === "op" ? `<div class="prov-node command"><span class="prov-label">operation</span>${esc(P.OPNAME[t.op] || t.op)}: ${esc(P.OPRULE[t.op] || "")}</div>` + arrow : "") +
            `<div class="prov-node output"><span class="prov-label">result${fmt ? " · shown as " + esc(fmt) : ""}</span><span class="prov-output-value">${esc(shown)}</span></div></div>` +
            dataSection(files, null);
        } else {
          html += '<p class="ev-note">Computed when the page is built. Its operands are not shown: only + − × ÷ over numbers and variables can be traced' +
            (d.why ? ` (${esc(d.why)})` : "") + ".</p>";
        }
        html += '<div class="ev-h"><span>Record</span></div><dl class="ev-kv">' +
          `<dt>expression</dt><dd><code>${esc(d.expr)}</code></dd>` +
          (t ? `<dt>exact value</dt><dd>${esc(String(t.value))}</dd>` +
            `<dt>as a DAPPER derivation</dt><dd>${d.dapper ? "<code>" + esc(d.dapper) + "</code>" : "none: " + esc(d.dapper_why || "")}</dd>` : "") + "</dl>";
        body.innerHTML = html;
        locate(scores);
      }
      function showLoose(el) {
        body.innerHTML = head("Number", el.dataset.var) + `<div><span class="ev-value">${esc(el.textContent)}</span></div>` +
          '<span class="ev-state asserted">○ Typed by hand</span><p class="ev-note">No claim, file or run is recorded for this number.</p>' +
          declared(el);
        locate(null);
      }
      function showExternal(el) {
        body.innerHTML = head("Number", el.dataset.var) + `<div><span class="ev-value">${esc(el.textContent)}</span></div>` +
          '<span class="ev-state described">◎ Read from a data file</span>' +
          '<p class="ev-note">Read from a data file listed under external_data; no claim is recorded for it.</p>';
        locate(null);
      }
      function showDescribed(el) {
        let graph = "";
        try {
          if (typeof renderProvenance === "function") {
            renderProvenance(JSON.parse(el.dataset.provenance), el.dataset.var, el.dataset.fmt || "", el.textContent);
            graph = body.innerHTML;
          }
        } catch (err) { console.error(err); }
        body.innerHTML = head("Number", el.dataset.var) + `<div><span class="ev-value">${esc(el.textContent)}</span></div>` +
          '<span class="ev-state described">◎ With a provenance note</span>' +
          '<p class="ev-note">No claim in the evidence file is behind this number. Its provenance note, from the manifest:</p>' + graph;
        locate(null);
      }
      function render() {
        if (!current) return;
        titleEl.textContent = "Evidence";
        if (current.el && current.type === "derived") return showDerived(current.el);
        if (current.el && current.type === "described") return showDescribed(current.el);
        if (current.el && current.type === "external") return showExternal(current.el);
        if (current.el && current.type === "loose") return showLoose(current.el);
        const o = obj(current.handle);
        const kind = o ? o.kind : null;
        if (kind === "claim") showClaim(current.handle, current.score, current.el);
        else if (kind === "file") showFile(current.handle, current.what);
        else if (kind === "run") showRun(current.handle);
        else if (kind === "pipeline") showPipeline(current.handle);
        else if (kind === "account") showAccount(current.handle);
        else showOther(current.handle);
      }
      function openPanel(el, what) {
        if (active) active.classList.remove("var-active");
        active = el; if (el) el.classList.add("var-active");
        current = what; render(); panelEl.scrollTop = 0;
        layoutEl.classList.add("prov-open"); panelEl.setAttribute("aria-hidden", "false");
      }
      function closePanel() {
        if (active) active.classList.remove("var-active");
        active = null; current = null; locate(null); titleEl.textContent = "Provenance";
        layoutEl.classList.remove("prov-open"); panelEl.setAttribute("aria-hidden", "true");
      }

      // Capture phase, so the builder's own click handler does not also run.
      document.addEventListener("click", (e) => {
        const review = document.body.dataset.mode === "review";
        const seg = e.target.closest("[data-trace]");
        if (seg) { traceView = seg.dataset.trace; const y = panelEl.scrollTop; render(); panelEl.scrollTop = y; e.stopPropagation(); return; }
        const lnk = e.target.closest(".ev-link");
        if (lnk) {
          e.preventDefault(); e.stopPropagation();
          openPanel(active, { handle: lnk.dataset.handle, score: lnk.dataset.score });
          return;
        }
        if (e.target.closest("#provenance-panel .prov-close")) { closePanel(); return; }
        const chip = e.target.closest(".dapper-chip");
        const v = e.target.closest(".var[data-state]");
        const btn = e.target.closest(".trace-btn");
        const hit = chip || v || btn;
        if (!hit) return;
        if (!review) { if (!chip) { e.preventDefault(); e.stopPropagation(); } return; } // a publication has no panel
        e.preventDefault(); e.stopPropagation();
        if (active === hit) { closePanel(); return; }
        if (chip) openPanel(chip, { handle: chip.dataset.handle });
        else if (btn) openPanel(btn, { handle: btn.dataset.file, what: btn.dataset.what });
        else if (v.dataset.handle) openPanel(v, { handle: v.dataset.handle, score: v.dataset.var, el: v });
        else if (v.dataset.state === "derived" || v.dataset.state === "derived-open") openPanel(v, { type: "derived", el: v });
        else if (v.dataset.source === "external_data") openPanel(v, { type: "external", el: v });
        else if (v.dataset.state === "described" && v.dataset.provenance) openPanel(v, { type: "described", el: v });
        else openPanel(v, { type: "loose", el: v });
      }, true);
      document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePanel(); });
    })();
