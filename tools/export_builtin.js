/* 從 index.html 匯出內建資料與預覽圖到 data/。
   用法：node tools/export_builtin.js [--previews-only] [--all-previews]
   - 不帶參數：重寫 data/modules.json、data/symbols.json（內建資料），並產生全部預覽圖
   - --previews-only：只依現有 data/modules.json、data/symbols.json 補產缺少的預覽圖（給 GitHub Action 用）
   需要 playwright 或 playwright-core（CI 用系統 Chrome：PW_CHANNEL=chrome） */
const fs = require("fs"), path = require("path");
let pw; try { pw = require("playwright"); } catch (e) { pw = require("playwright-core"); }
const ROOT = path.resolve(__dirname, ".."), DATA = path.join(ROOT, "data");
const args = process.argv.slice(2), ONLY = args.includes("--previews-only"), ALL = args.includes("--all-previews") || !ONLY;

(async () => {
  const opt = {}; if (process.env.PW_CHANNEL) opt.channel = process.env.PW_CHANNEL;
  const b = await pw.chromium.launch(opt);
  const p = await b.newPage();
  const errs = []; p.on("pageerror", e => errs.push(e.message));
  /* 用 #nodata 讓頁面不去讀 data/，拿到的是程式內建資料 */
  await p.goto("file://" + path.join(ROOT, "index.html") + "#nodata");
  await p.waitForFunction(() => window.__lib138 && window.SYM);
  let mods, syms;
  if (ONLY) {
    mods = JSON.parse(fs.readFileSync(path.join(DATA, "modules.json"), "utf8"));
    syms = JSON.parse(fs.readFileSync(path.join(DATA, "symbols.json"), "utf8"));
  } else {
    const r = await p.evaluate(() => {
      const L = window.__lib138.data;
      const mods = { cats: L.cats, guide: L.guide || [], mods: L.mods.map((m, i) => Object.assign({ status: "啟用", sort: (i + 1) * 10 }, m)) };
      const syms = Object.keys(SYM).map((k, i) => {
        const d = SYM[k], fake = { type: k, props: { stations: 3 }, mir: 0, rot: 0, x: 0, y: 0 };
        let sz = { w: d.w, h: d.h }, ports = [];
        try { sz = sizeOf(fake); } catch (e) {}
        try { ports = (d.ports ? d.ports(fake) : []).map(q => q.id + ":" + q.x + "," + q.y); } catch (e) {}
        return { id: k, nm: d.nm, cat: d.cat, ds: d.ds || "", w: sz.w, h: sz.h, ports: ports.join("; "), sort: (i + 1) * 10, status: d.hidden ? "隱藏" : "啟用", src: "內建" };
      });
      return { mods, syms: { syms } };
    });
    mods = r.mods; syms = r.syms;
    fs.mkdirSync(DATA, { recursive: true });
    fs.writeFileSync(path.join(DATA, "modules.json"), JSON.stringify(mods));
    fs.writeFileSync(path.join(DATA, "symbols.json"), JSON.stringify(syms, null, 1));
  }
  /* 預覽圖 */
  /* 後端新增的符號也要畫得出來 */
  if (ONLY) await p.evaluate(s => { try { window.__data164.apply(null, s, null); } catch (e) {} }, syms);
  const pm = path.join(DATA, "preview", "mod"), ps = path.join(DATA, "preview", "sym");
  fs.mkdirSync(pm, { recursive: true }); fs.mkdirSync(ps, { recursive: true });
  const needM = mods.mods.filter(m => ALL || !fs.existsSync(path.join(pm, m.id + ".svg")));
  const needS = syms.syms.filter(s => ALL || !fs.existsSync(path.join(ps, s.id + ".svg")));
  const out = await p.evaluate(([mm, ss]) => {
    const head = '<?xml version="1.0" encoding="UTF-8"?>\n';
    function fin(svg) {
      svg.setAttribute("xmlns", "http://www.w3.org/2000/svg");
      svg.removeAttribute("class"); svg.removeAttribute("aria-hidden");
      const vb = svg.getAttribute("viewBox").split(" ").map(Number);
      svg.setAttribute("width", Math.round(vb[2])); svg.setAttribute("height", Math.round(vb[3]));
      svg.setAttribute("style", "background:#fff");
      return head + svg.outerHTML;
    }
    const r = { mod: {}, sym: {} };
    mm.forEach(m => { try { r.mod[m.id] = fin(window.__lib138.mini(m, true)); } catch (e) { r.mod[m.id] = null; } });
    ss.forEach(s => {
      try {
        const d = SYM[s.id]; if (!d) return;
        const fake = { type: s.id, props: { stations: 3 }, mir: 0, rot: 0, x: 0, y: 0 }, sz = sizeOf(fake);
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("viewBox", "-6 -6 " + (sz.w + 12) + " " + (sz.h + 12));
        const g = document.createElementNS("http://www.w3.org/2000/svg", "g"); svg.appendChild(g); d.draw(g, fake);
        r.sym[s.id] = fin(svg);
      } catch (e) { r.sym[s.id] = null; }
    });
    return r;
  }, [needM, needS]);
  let n = 0;
  for (const [k, v] of Object.entries(out.mod)) if (v) { fs.writeFileSync(path.join(pm, k + ".svg"), v); n++; }
  for (const [k, v] of Object.entries(out.sym)) if (v) { fs.writeFileSync(path.join(ps, k.replace(/[^\w.-]/g, "_") + ".svg"), v); n++; }
  console.log("modules", mods.mods.length, "symbols", syms.syms.length, "previews written", n, errs.length ? "page errors: " + errs.join(" | ") : "");
  await b.close();
})();
