/* Tests for the page: its own script, driven with keys and mouse clicks against the real server, with made-up recordings and a
stand-in for the sound model. They need node and the Python that runs Listen, nothing else.

Run with:  node tests/test_page.js      or only some:  node tests/test_page.js undo thai */
"use strict";
const assert = require("assert"), fs = require("fs"), path = require("path"), vm = require("vm"), { spawn } = require("child_process");
const ROOT = path.dirname(__dirname), sleep = ms => new Promise(r => setTimeout(r, ms));
const PYTHON = process.env.PYTHON || [".venv/Scripts/python.exe", ".venv/bin/python"].map(f => path.join(ROOT, f)).find(f => fs.existsSync(f)) || "python";

// ---------- the real server with a small survey, told over stdin what the next test needs ----------
const SERVER = String.raw`
import ast, atexit, itertools, json, os, shutil, sys, tempfile, threading, time
from pathlib import Path
sys.path[:0] = [os.getcwd(), str(Path("tests").resolve())]
import test_scan as made      # its made-up recordings and its stand-in for the sound model
from listen import engine, names, second_opinion, server

class Opinion:                # instead of BSG-BAT
    path, name, species = "x", "BSG-BAT 0.21", ["Myotis daubentonii"]
    def __init__(self, folder): pass
    def opinion(self, y): return {"species": "Myotis daubentonii", "p": .9, "next": "Myotis daubentonii", "next_p": .1, "background": .1}

second_opinion.Model = Opinion
slow, learn = [0], engine.Survey.suggest
engine.Survey.suggest = lambda self: (time.sleep(slow[0]), learn(self))[1]     # learning takes as long as the test says

def ways(n):
    """Every text an expression can give, with 7 for what is filled in."""
    if isinstance(n, ast.Constant): return [str(n.value)]
    if isinstance(n, ast.JoinedStr): return ["".join(x) for x in itertools.product(*map(ways, n.values))]
    if isinstance(n, ast.FormattedValue): return ways(n.value) if isinstance(n.value, ast.IfExp) else ["7"]
    if isinstance(n, ast.IfExp): return ways(n.body) + ways(n.orelse)
    if isinstance(n, ast.BinOp): return [a + b for a in ways(n.left) for b in ways(n.right)]
    if isinstance(n, ast.BoolOp): return [w for v in n.values for w in ways(v)]
    return ["7"]

def texts():
    """What the Python side says to the user, read from its source, so a new message cannot be forgotten."""
    found = [names.UNKNOWN, names.NOT_A_BAT, "GUANO metadata", "AudioMoth metadata", "filename", "file date", *engine.REGIONS, *sum(engine.CONTEXT_OPTIONS.values(), [])]
    for f in ("engine", "server", "detect", "reference", "second_opinion", "report", "calls"):
        for n in ast.walk(ast.parse(Path("listen", f + ".py").read_text(encoding="utf8"))):
            said = []
            if isinstance(n, ast.Call) and n.args:
                name = getattr(n.func, "attr", getattr(n.func, "id", ""))
                if name in ("progress", "ValueError", "RuntimeError"): said = [n.args[0]]
                if name == "append" and getattr(n.func.value, "id", "") in ("problems", "other"): said = n.args[0].elts[1:] if isinstance(n.args[0], ast.Tuple) else n.args[:1]
            if isinstance(n, ast.Dict): said = [v for k, v in zip(n.keys, n.values) if getattr(k, "value", "") in ("error", "reason", "hint")]
            if isinstance(n, ast.Assign):
                to = [getattr(x, "attr", "") for t in n.targets for x in getattr(t, "elts", [t])]
                if "notice" in to: said = [n.value]
                if "log" in to: said = [e for x in ast.walk(n.value) if isinstance(x, ast.List) for e in x.elts]
            found += [w for v in said for w in ways(v)]
    sounds = [s for s in found if s.startswith(("typical of", "unclear"))]
    found += [engine.Survey.who(None, {"label": None, "sound": {"hint": s}}) for s in sounds]     # as the charts shorten them
    return sorted({w for w in found if any(c.isalpha() for c in w)})

tmp = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, tmp, ignore_errors=True)
base, app = tmp / "base", server.App()
for i in range(12):           # four kinds of sound, three passes each
    made.recording(base / f"{i:02d}.wav", [(.1, 40 + i % 4 * 15)], seconds=1.1, sr=192_000, seed=i)
s = made.scan(base)
s.label([0], "Myotis muricola"); s.label([1], "Hipposideros larvatus")
night = tmp / "night"         # and one evening of 45 passes, to count
for i in range(5):
    made.recording(night / "River" / f"20261024_20{i}000.wav", [(.1 + j * 1.2, 40 + (i + j) % 4 * 15) for j in range(9)], seconds=11, sr=192_000, seed=20 + i)
made.scan(night)
for i, name in enumerate(("Myotis muricola", "Hipposideros larvatus", "Rhinolophus affinis", "Kerivoula papillosa", "Taphozous melanopogon")):
    made.recording(tmp / "library" / name / "a.wav", [(.1, 40 + i * 11)], seconds=1.1, sr=192_000, seed=50 + i)
srv = server.serve(app, 0)
threading.Thread(target=srv.serve_forever, daemon=True).start()
print(json.dumps({"port": app.port, "library": str(tmp / "library")}), flush=True)
for line in sys.stdin:
    ask, out = json.loads(line), {}
    slow[0] = 0
    if "open" in ask:         # a fresh copy of the survey for every test
        out["folder"] = str(shutil.copytree(night if ask.get("night") else base, tmp / ask["open"]))
        for name in ask.get("extra", []): (tmp / ask["open"] / name).write_bytes(b"x")
        for _ in range(2):    # what the test before may have left running, then this survey
            while app.state == "scanning": time.sleep(.01)
            if app.survey is None or str(app.survey.folder) != out["folder"]: assert app.open(out["folder"], None, False) == {"ok": True}
    if ask.get("texts"): out["texts"] = texts()
    slow[0] = ask.get("slow", 0)
    print(json.dumps(out), flush=True)
srv.shutdown(); srv.server_close()
`;

// ---------- a very small browser: what this page uses, with a keyboard, a mouse and a focus that behave like the real ones ----------
const VOID = new Set(["br", "hr", "img", "input", "link", "meta"]), FIELDS = "button, input, select, textarea";
const decode = s => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, k) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" })[k]);

function matcher(selector) {   // lists, descendants, children, tag, #id, .class, [attribute], [attribute="value"], :not()
  const simple = text => {
    const tests = [];
    text.replace(/:not\((.*?)\)|\[([\w-]+)(?:=(?:"((?:[^"\\]|\\.)*)"|([^\]"]*)))?\]|([.#]?)((?:[\w-]|\\.)+|\*)/g, (_, not, attr, quoted, bare, kind, name) => {
      const want = (quoted ?? bare ?? "").replace(/\\(.)/g, "$1");
      if (not) { const no = matcher(not); tests.push(e => !no(e)); }
      else if (attr) tests.push(e => attr in e.attrs && (quoted === undefined && bare === undefined || e.attrs[attr] === want));
      else tests.push(e => kind === "#" ? e.id === name : kind === "." ? e.className.split(/\s+/).includes(name) : name === "*" || e.tagName === name.toUpperCase());
    });
    return e => tests.every(t => t(e));
  };
  const any = selector.match(/(?:[^,"([]|"(?:[^"\\]|\\.)*"|\([^)]*\)|\[(?:[^\]"]|"(?:[^"\\]|\\.)*")*\])+/g).map(one => {
    const steps = one.trim().match(/\s*>\s*|\s+|(?:[^\s>"[]|\[(?:[^\]"]|"(?:[^"\\]|\\.)*")*\])+/g).map(s => /^\s*>\s*$/.test(s) ? ">" : /^\s+$/.test(s) ? " " : simple(s));
    const fits = (e, k) => {
      if (!e || !steps[k](e)) return false;
      if (!k) return true;
      if (steps[k - 1] === ">") return fits(e.up, k - 2);
      for (let up = e.up; up; up = up.up) if (fits(up, k - 2)) return true;
      return false;
    };
    return e => fits(e, steps.length - 1);
  });
  return e => any.some(f => f(e));
}

class El {
  constructor(doc, tag, attrs = {}) { Object.assign(this, { doc, tagName: tag.toUpperCase(), attrs, kids: [], up: null, style: {}, clientHeight: 0 }); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  flag(k, on) { if (on) this.attrs[k] = ""; else delete this.attrs[k]; }
  get id() { return this.attrs.id || ""; } set id(v) { this.attrs.id = v; }
  get className() { return this.attrs.class || ""; } set className(v) { this.attrs.class = v; }
  get title() { return this.attrs.title || ""; } set title(v) { this.attrs.title = v; }
  get disabled() { return "disabled" in this.attrs; } set disabled(v) { this.flag("disabled", v); }
  get hidden() { return "hidden" in this.attrs; } set hidden(v) { this.flag("hidden", v); }
  get checked() { return this._checked ?? "checked" in this.attrs; } set checked(v) { this._checked = v; }
  get defaultValue() { return this.attrs.value || ""; } set defaultValue(v) { this._value = this.value; this.attrs.value = v; }
  get value() {
    if (this.tagName !== "SELECT") return this._value ?? this.defaultValue;
    const all = this.querySelectorAll("option");
    return this._value ?? (all.find(o => "selected" in o.attrs) || all[0])?.defaultValue;
  }
  set value(v) { this._value = String(v); }
  get dataset() { return Object.fromEntries(Object.entries(this.attrs).filter(([k]) => k.startsWith("data-")).map(([k, v]) => [k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()), v])); }
  get classList() {
    const all = () => this.className.split(/\s+/).filter(Boolean), set = (c, on) => { this.className = [...all().filter(x => x !== c), ...on ? [c] : []].join(" "); };
    return { add: c => set(c, true), remove: c => set(c, false), toggle: (c, on = !all().includes(c)) => set(c, on), contains: c => all().includes(c) };
  }
  get textContent() { return this.kids.map(k => typeof k === "string" ? k : k.textContent).join(""); }
  set textContent(s) { this.empty(); this.kids = [String(s)]; }
  set innerHTML(html) { this.empty(); parse(html, this); }
  empty() { for (const k of this.kids) if (typeof k !== "string") k.up = null; this.kids = []; }
  append(...all) { for (const k of all) { if (typeof k !== "string") k.up = this; this.kids.push(k); } }
  get isConnected() { let e = this; while (e.up) e = e.up; return e === this.doc.documentElement; }
  get all() { return this.kids.flatMap(k => typeof k === "string" ? [] : [k, ...k.all]); }
  matches(s) { return matcher(s)(this); }
  closest(s) { const m = matcher(s); let e = this; while (e && !m(e)) e = e.up; return e; }
  querySelectorAll(s) { return this.all.filter(matcher(s)); }
  querySelector(s) { return this.querySelectorAll(s)[0] || null; }
  get takesFocus() { return this.isConnected && this.matches(FIELDS) && !this.disabled && !this.closest("[hidden]"); }
  focus() { if (this.takesFocus) this.doc.moveFocus(this); }
  blur() { if (this.doc.activeElement === this) this.doc.moveFocus(null); }
  click() { this.doc.press(this, 0); }
  play() { this.doc.played.push(this.src); return Promise.resolve(); }
  pause() { this.doc.stopped++; }
}

function parse(html, into) {   // strict: a tag that is not closed, or a quote that breaks out of its attribute, fails the test
  let at = into;
  const option = () => { if (at.tagName === "OPTION") at = at.up; };   // the one tag that ends by itself here
  const rest = html.replace(/<!--[\s\S]*?-->|<\/([\w-]+)\s*>|<([\w-]+)((?:\s+[\w:-]+(?:="[^"]*")?)*)\s*\/?>|[^<]+/g, (piece, close, tag, attrs) => {
    if (tag === "option" || close && close !== "option") option();
    if (close) { assert.strictEqual(close.toUpperCase(), at.tagName, "wrong nesting: " + piece); at = at.up; }
    else if (tag) {
      const e = new El(into.doc, tag, Object.fromEntries([...attrs.matchAll(/([\w:-]+)(?:="([^"]*)")?/g)].map(m => [m[1], decode(m[2] || "")])));
      at.append(e);
      if (!VOID.has(tag) && !piece.endsWith("/>")) at = e;
    } else if (!piece.startsWith("<!--")) at.append(decode(piece));
    return "";
  });
  option();
  assert(!rest && at === into, "not well-formed HTML: " + (rest || at.tagName).slice(0, 200));
}

class Doc extends El {
  constructor(win) { super(null, "document"); Object.assign(this, { doc: this, win, heard: [], played: [], stopped: 0, documentElement: this, body: this }); }
  createElement(tag) { return new El(this, tag); }
  addEventListener(type, f, capture = false) { this.heard.push([type, f, capture]); }
  get activeElement() { return this.active && this.active.takesFocus ? this.active : this.body; }
  moveFocus(to) {
    const from = this.activeElement;
    if (from === to) return;
    this.active = to;
    if (from.matches("input[type=text], input[type=number]") && from.value !== from.was) this.fire(from, "change");
    if (to) to.was = to.value;
  }
  fire(target, type, more = {}) {
    const e = { type, target, detail: 0, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...more }, way = [];
    for (let x = target; x; x = x.up) way.push(x);
    const heard = capture => this.heard.filter(h => h[0] === type && !!h[2] === capture).forEach(h => h[1](e));
    heard(true);
    for (const x of way) if (typeof x["on" + type] === "function") x["on" + type](e);
    heard(false);
    return e;
  }
  press(el, detail) {   // what the browser does when a button or tick box is pressed, however that came about
    if (el.disabled) return;
    if (el.matches("input[type=checkbox]")) el.checked = !el.checked;
    this.fire(el, "click", { detail });
  }
}

class Page {
  static async open(base) {
    const p = new Page(), html = await (await fetch(base + "/")).text(), code = [];
    const doc = p.doc = new Doc();
    parse(html.replace(/^[\s\S]*<body>|<\/body>[\s\S]*$|<script(?: src="([^"]*)")?>([\s\S]*?)<\/script>/g, (_, src, text) => { if (src || text) code.push([src, text]); return ""; }), doc);
    Object.assign(p, { base, running: 0, log: [], timers: [], closed: false, heard: [] });
    const later = (set, f, ms) => { const id = set(f, ms); p.timers.push(id); return id; };
    p.win = {
      document: doc, console, Blob, location: { hash: "" }, scrollTo() {}, CSS: { escape: s => String(s).replace(/[^\w-]/g, "\\$&") },
      localStorage: { getItem: () => null, setItem() {} },
      setTimeout: (f, ms) => later(setTimeout, f, ms), clearTimeout, setInterval: (f, ms) => later(setInterval, f, ms / 20), clearInterval,
      addEventListener: (type, f) => p.heard.push([type, f]), fetch: (url, o) => p.fetch(url, o),
      navigator: { language: "en", sendBeacon: (url, blob) => { p.left = blob.text().then(body => fetch(base + url, { method: "POST", headers: { "Content-Type": blob.type, Origin: base }, body })); return true; } },
    };
    p.win.window = p.win;
    vm.createContext(p.win);
    for (const [src, text] of code) vm.runInContext(src ? await (await fetch(base + src)).text() : text, p.win, { filename: src || "index.html" });
    await p.until(() => p.$("#main").kids.length);
    await p.idle();
    return p;
  }
  async fetch(url, o = {}) {
    if (this.closed) return new Promise(() => { });
    if (this.broken) throw new TypeError("no network");
    const entry = { url, body: o.body ? JSON.parse(o.body) : null, alone: !this.running };
    if (o.method === "POST") this.log.push(entry);
    this.running++;
    try {
      const r = await fetch(this.base + url, { ...o, headers: { ...o.headers, Origin: this.base } }), text = await r.text();
      return { status: r.status, json: async () => JSON.parse(text) };
    } finally { this.running--; }
  }
  run(code) { return vm.runInContext(code, this.win); }
  close() { this.heard.filter(h => h[0] === "pagehide").forEach(h => h[1]({})); this.quit(); }
  quit() { this.closed = true; this.timers.forEach(clearTimeout); }

  // ---- what the user sees ----
  $(s) { return this.doc.querySelector(s); }
  get text() { return this.$("#main").textContent.replace(/\s+/g, " "); }
  get message() { const t = this.$("#toast"); return t.style.display === "block" ? t.textContent : ""; }
  get pass() { const i = this.$(".qr .screen img"); return i ? +i.attrs.src.match(/\d+/)[0] : null; }
  get offered() { return this.$(".confirm")?.dataset.qlabel; }
  name(e) { return e.attrs["aria-label"] || e.kids.map(k => typeof k === "string" ? k : k.tagName === "KBD" ? "" : k.textContent).join("").replace(/\s+/g, " ").trim(); }
  button(name, inside = this.doc) { const b = inside.querySelectorAll("button").find(b => !b.closest("[hidden]") && this.name(b) === name); assert(b, `no button "${name}" on: ${this.text.slice(0, 300)}`); return b; }
  get focus() { const a = this.doc.activeElement; return a === this.doc.body ? null : a; }

  // ---- what the user does ----
  key(key, { code = "", shift = false, ctrl = false, times = 1 } = {}) {
    let armed = null;
    for (let n = 0; n < times; n++) {   // times: held down, the keyboard repeats it
      const at = this.doc.activeElement, e = this.doc.fire(at, "keydown", { key, code, shiftKey: shift, ctrlKey: ctrl, metaKey: false, altKey: false, repeat: n > 0 });
      if (e.defaultPrevented) continue;
      if (key === "Tab") { const all = this.doc.all.filter(x => x.takesFocus); this.doc.moveFocus(all[(all.indexOf(at) + (shift ? all.length - 1 : 1)) % all.length]); }
      else if (key === "Enter" && at.matches("button")) this.doc.press(at, 0);
      else if (key === " " && at.matches("button, input[type=checkbox]")) armed = at;
      else if (key.length === 1 && !ctrl && at.matches("input[type=text]")) at.value += key;
    }
    if (armed && armed === this.doc.activeElement) this.doc.press(armed, 0);   // Space presses when it is let go
  }
  type(text) { for (const c of text) this.key(c); }
  tabTo(what) {   // the name of a button, or [an attribute]
    for (let n = 0; n < 80; n++) { this.key("Tab"); if (this.focus && (what[0] === "[" ? this.focus.matches(what) : this.name(this.focus) === what)) return; }
    assert.fail(`Tab never reaches ${what}`);
  }
  click(el) {   // with the mouse
    if (typeof el === "string") el = this.button(el);
    const down = this.doc.fire(el, "mousedown", { detail: 1 });
    if (!down.defaultPrevented) { const f = el.closest(FIELDS); this.doc.moveFocus(f && f.takesFocus ? f : null); }
    this.doc.press(el, 1);
    const box = el.matches("label") && el.querySelector("input");   // the words beside a tick box
    if (box) { box.focus(); this.doc.press(box, 0); }
  }
  async until(f, ms = 20000) { const t = Date.now(); while (!f()) { assert(Date.now() - t < ms, "waited too long for " + f); await sleep(10); } }
  async idle() { for (let quiet = 0; quiet < 3; quiet = this.running ? 0 : quiet + 1) await sleep(4); }
}

// ---------- the tests ----------
let ask, LIBRARY;
const TESTS = {
  async a_button_that_has_the_focus_takes_enter_and_space({ page, disk }) {
    let id = page.pass;
    assert(page.offered && page.offered !== "Not a bat");
    page.tabTo("Not a bat"); page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], "Not a bat");
    id = page.pass; const labelled = disk().filter(Boolean).length;
    page.key("Enter"); page.key(" "); await page.idle();   // once more by mistake: nobody has looked at this pass yet
    assert.deepStrictEqual([page.pass, disk().filter(Boolean).length], [id, labelled]);
    page.tabTo("Not in my library"); page.key(" "); await page.idle();
    assert.strictEqual(disk()[id], "Unknown (not in library)");
    id = page.pass; page.tabTo("Skip"); page.key("Enter"); page.key("Enter"); await page.idle();
    assert(page.pass !== id && page.name(page.focus) === "Skip" && page.run("Q.pos") >= 2);
    page.tabTo("Confirm"); id = page.pass; const offered = page.offered; page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], offered);
    const before = disk();
    page.tabTo("To review"); page.key("Enter"); assert(page.$(".cluster"));
    page.tabTo('[data-view="quick"]'); page.key(" "); assert(page.pass !== null);
    page.tabTo("Export"); page.key("Enter"); await page.idle(); assert(/activity\.csv/.test(page.text));
    assert.deepStrictEqual(disk(), before);
  },

  async enter_does_what_stands_on_the_screen({ page, disk }) {
    const id = page.pass;
    await ask({ slow: .3 }); page.key("x"); await page.until(() => page.running); page.key("ArrowLeft");   // back while Listen is still learning: its old suggestion must not stand there for Enter
    assert(page.pass === id && page.running && !page.offered && !page.$(".alt") && /Already labelled/.test(page.text), page.text); page.key("Enter"); await page.idle(); await ask({}); assert.strictEqual(disk()[id], "Not a bat");
    page.key("ArrowLeft"); assert(page.pass === id && !page.offered);   // back on a labelled pass: Enter keeps the label
    page.key("Enter"); await page.idle(); assert(page.pass !== id && disk()[id] === "Not a bat");
    const now = page.pass, before = disk();   // a pass without a clear call: only guesses, so Enter asks for a name
    page.run(`Object.assign(survey.passes[${now}], { suggestion: null, confidence: null, genus: null, measures: {}, top: [["Rhinolophus affinis", .5], ["Not a bat", .3]] }); render()`);
    assert(/No clear call/.test(page.text) && !page.offered);
    page.key("Enter"); await page.idle(); assert(page.focus.id === "qtype" && page.pass === now); assert.deepStrictEqual(disk(), before);
    page.key("Escape"); page.key("1"); await page.idle(); assert.strictEqual(disk()[now], "Rhinolophus affinis");
    const last = page.pass, want = disk(); want[last] = "Kerivoula papillosa";
    page.key("/"); page.type("Kerivoula papillosa"); page.run(`survey.passes[${last}].label = "Not a bat"`);   // a second window was quicker
    page.key("Enter"); await page.idle(); assert.deepStrictEqual(disk(), want);   // the pass on the screen, not the one after it
  },

  async a_label_that_cannot_be_saved_goes_back({ page, disk }) {
    const shown = () => page.run("survey.passes.map(p => p.label)");
    const id = page.pass; page.key("x"); await page.idle(); page.key("ArrowLeft"); assert.strictEqual(page.pass, id);
    page.broken = true;
    page.key("n"); await page.idle(); assert(disk()[id] === "Not a bat" && /Could not save/.test(page.message));
    assert.deepStrictEqual(shown(), disk());
    page.click(page.$('[data-view="todo"]')); page.click(page.$("[data-noise]")); await page.idle(); assert(/Could not save/.test(page.message));
    assert.deepStrictEqual(shown(), disk());
    page.broken = false;
    const open = disk().filter(l => !l).length; page.click(page.$("[data-noise]")); await page.idle(); assert(disk().filter(l => !l).length < open);
    assert.deepStrictEqual(shown(), disk());
  },

  async what_the_table_leaves_out_is_one_click_away({ page, disk }) {
    page.click(page.$('[data-view="season"]')); page.run('survey.passes.forEach(p => { if (!p.label) p.suggestion = "Myotis muricola"; }); render()'); assert(!page.$("[data-unchecked]"));
    page.run('[9, 3, 6].forEach(i => { survey.passes[i].suggestion = "Not a bat"; }); survey.passes[0].suggestion = "Not a bat"; render()');   // pass 0 has a label: somebody has looked
    assert(/nobody has checked them: 3\. Some can be bats/.test(page.text), page.text);
    page.click("Look through them");
    const files = page.run("Q.order.map(i => survey.passes[i].file)"); assert.deepStrictEqual([...files], [...files].sort()); assert.strictEqual(files.length, 3);
    page.run('[[9, "19:05"], [3, "20:00"], [6, "21:30"]].forEach(([i, t]) => { survey.passes[i].time = { iso: `2026-10-24T${t}:00`, hour: 20, source: "filename" }; }); view = "season"; render()');
    page.click("Look through them"); assert.deepStrictEqual([...page.run("Q.order")], [9, 3, 6]);   // as they were recorded, whatever the files are called
    const ids = [...page.run("Q.order")]; assert.deepStrictEqual([...ids].sort(), [3, 6, 9]); assert(page.pass === ids[0] && page.offered === "Not a bat");
    page.key("Enter"); await page.idle(); assert(page.pass === ids[1] && disk()[ids[0]] === "Not a bat");
    page.key("/"); page.type("Kerivoula papillosa"); page.key("Enter"); await page.idle(); assert(page.pass === ids[2] && disk()[ids[1]] === "Kerivoula papillosa");
    page.key("s"); assert(page.pass === null && /passes still have no label/.test(page.text)); page.click("Go through them again"); assert(page.run("Q.order.length") > 3);
    page.run('survey.passes[5].label = null; survey.passes[5].suggestion = "Not a bat"'); page.click("Export"); await page.idle(); page.click("Look through them"); assert(page.pass !== null && page.run("view") === "quick");
  },

  async a_night_is_counted_from_random_answers({ page, disk }) {
    page.click(page.$('[data-view="season"]')); assert(!/Count a night/.test(page.text));   // 12 passes are no night
    const c = { site: "River", night: "2026-10-24", passes: 400, answered: 0, next: [7, 2, 9], all: null, kinds: {}, more: null };
    page.run(`survey.counts = [${JSON.stringify(c)}]; render()`); assert(/Count a night/.test(page.text) && /River · 2026-10-24/.test(page.text) && !/All nights of a site/.test(page.text));
    page.run(`survey.counts = [${JSON.stringify({ ...c, night: null })}, ${JSON.stringify(c)}]; render()`); assert(/River · all nights together/.test(page.text) && /All nights of a site together take about/.test(page.text));
    page.click(page.doc.querySelectorAll("[data-count]")[1]); assert(page.pass === 7 && /0 answered. A first number comes after 30/.test(page.text), page.text);
    page.run('survey.counts[1] = { ...survey.counts[1], answered: 40, all: { passes: 120, from: 70, to: 190, good: false }, more: 260, next: [7, 2, 9, 4, 11] }; render()');   // the server has sent the next ones
    assert(/40 answered, about 120 bat passes \(70 to 190\)\. About 260 more answers/.test(page.text), page.text);
    assert.deepStrictEqual([...page.run("Q.order")], [7, 2, 9, 4, 11]);
    page.key("s"); assert(page.pass === 2 && /comes back in a moment/.test(page.message) && page.$("#toast").className === "up");   // it does not get lost, and the message does not lie on the buttons
    assert.deepStrictEqual([...page.run("Q.order")], [2, 9, 4, 11, 7]);
    page.run("survey.counts[1].all.good = true; render()"); assert(/You can stop here or go on/.test(page.text));
    page.run('const many = Array.from({ length: 250 }, (_, i) => ({ ...survey.counts[1], site: "Site " + i, waiting: i && 0 || 12 })); survey.counts.push(...many); view = "season"; render()');
    assert(page.doc.querySelectorAll("[data-count]").length === 252 && /40 \(\+12\)/.test(page.text) && /In brackets/.test(page.text)); page.run('survey.counts.splice(2); view = "quick"; render()');   // every night can be counted
    page.key("x"); await page.idle(); assert(disk()[2] === "Not a bat");
    page.click(page.$('[data-view="quick"]')); assert(!/A first number|You can stop here/.test(page.text) && page.run("Q.counting") === null);
  },

  async a_count_is_the_answer_of_the_user_and_not_of_listen({ page, disk }) {
    const c = { site: "", night: "2026-10-24", passes: 400, answered: 0, next: [7, 2, 9], all: null, kinds: {}, more: null };
    const hints = `for (const i of [7, 2]) Object.assign(survey.passes[i], { sound: { type: "x", hint: "typical of horseshoe bats (Rhinolophus)" }, unusual: { f_khz: 50, gap: .3, nearest: "Myotis ater", nearest_khz: 40 } });
      survey.self_check = { n: 12, right: 10, genus_right: 11, n_sure: 6, right_sure: 6 }; survey.counts = [${JSON.stringify(c)}]; survey.bands = [["Hipposideros larvatus", 70], ["Myotis muricola", 85]];`;
    page.run(hints + `Object.assign(survey.passes[7], { suggestion: "Not a bat", confidence: .9, misfit: null, top: [["Not a bat", .9], ["Rhinolophus affinis", .06], ["Myotis muricola", .04]] });
      Object.assign(survey.passes[2], { suggestion: "Rhinolophus affinis", confidence: .9, misfit: { low: 1, high: 2, f_khz: 3 }, top: [["Rhinolophus affinis", .9], ["Myotis muricola", .06], ["Kerivoula papillosa", .04]] });
      startCount(countKey(survey.counts[0]))`);
    const silent = () => !page.offered && !/Listen suggests|typical of|Unusual frequency|Frequency check|Group \d|matched|%/.test(page.text) && !page.$(".band");   // and no ruler with the species near this pitch
    const names = () => page.doc.querySelectorAll(".alt").map(b => b.dataset.qlabel), open = disk().filter(l => !l).length;
    for (const id of [7, 2]) {   // what Listen takes for a bat and what it takes for noise look the same
      assert(page.pass === id && silent() && /What is it\?/.test(page.text), page.text);
      assert.deepStrictEqual(names(), ["Hipposideros larvatus", "Myotis muricola"]);   // the two names of this survey, and not its guesses
      page.key("Enter"); assert(page.focus.id === "qtype" && disk().filter(l => !l).length === open); page.key("Escape");   // Enter agrees to nothing
      page.key("s");
    }
    assert(page.pass === 9); page.key("s"); assert(page.pass === 7); page.key("n"); await page.idle(); assert.strictEqual(disk()[7], "Unknown (not in library)");
    page.run(hints); page.key("ArrowLeft"); assert(page.pass === 7 && /Already labelled/.test(page.text) && silent(), page.text);   // nor afterwards, as long as the count goes on
    page.click(page.$('[data-view="quick"]')); assert(page.offered);   // outside the count Listen says again what it thinks
    page.run(hints + "Q.order = [2]; Q.pos = 0; render()"); assert(page.pass === 2 && page.$(".band.near") && /typical of/.test(page.text));
  },

  async a_real_night_is_counted_to_its_end({ page, disk }) {   // with the counts of the server, and everything that can come in between
    const go = () => { page.click(page.$('[data-view="season"]')); page.click(page.$("[data-count]")); }, said = n => assert(new RegExp(`\\b${n} answered`).test(page.text), page.text), learn = s => ask({ slow: s });
    go(); page.key("x"); page.key("n"); page.key("x"); await page.idle(); said(3);
    await learn(.3); const id = page.pass;   // Back while Listen is still learning: the answer stands, nothing else is offered, and Enter keeps it
    page.key("x"); await page.until(() => page.running); page.key("ArrowLeft"); assert(page.pass === id && page.running && /Already labelled/.test(page.text) && !page.offered && !/Listen suggests/.test(page.text), page.text);
    page.key("Enter"); assert(page.pass !== id); await page.idle(); await learn(0); assert.strictEqual(disk()[id], "Not a bat"); said(4);
    go(); page.key("z", { ctrl: true }); await page.idle(); assert(page.pass === id && !disk()[id]);   // an answer from before the count was opened again
    page.key("x"); await page.idle(); assert(page.pass !== null && page.pass !== id); said(4);
    const next = page.pass; page.key("x"); await page.idle(); said(5); await learn(.3);
    page.key("z", { ctrl: true }); page.key("x"); await page.idle(); await learn(0);   // the next answer is quicker than the Undo
    assert(!disk()[next] && page.run("Q.order.indexOf(" + next + ") >= Q.pos"));
    page.broken = true; page.key("x"); await page.idle(); page.broken = false; assert(/Could not save/.test(page.message));
    page.click("Not a bat"); await page.idle(); const second = page.pass; page.doc.press(page.button("Not a bat"), 2); await page.idle(); assert(page.pass === second && !disk()[second]);   // the second half of a double click
    for (let n = 0; page.pass !== null; n++) { assert(n < 60, "no end"); page.key("x"); await page.idle(); }
    said(45); assert(disk("looked").every(Boolean) && !/You can stop here|A first number/.test(page.text), page.text);
  },

  async a_label_for_a_whole_group_is_no_answer({ page, disk }) {
    let id = page.pass; page.key("x"); await page.idle(); assert(disk("looked")[id] === true);   // one pass on the screen, one answer
    page.click(page.$('[data-view="todo"]')); page.click(page.$("[data-noise]")); await page.idle();
    const [first, second] = disk().map((l, i) => l === "Not a bat" && i !== id ? i : -1).filter(i => i >= 0), before = disk(); assert(second && !disk("looked")[first] && !disk("looked")[second]);
    const c = { site: "", night: "2026-10-24", passes: 400, answered: 0, next: [first, second], all: null, kinds: {}, more: null };
    page.run(`survey.counts = [${JSON.stringify(c)}]; startCount(countKey(survey.counts[0]))`);
    assert(page.pass === first && /What is it\?/.test(page.text) && !/Labelled as|Already labelled/.test(page.text), page.text);
    page.key("x"); assert(page.pass === second); await page.idle();
    assert(disk("looked")[first] === true && !disk("looked")[second]); assert.deepStrictEqual(disk(), before);
    page.key("z", { ctrl: true }); await page.idle(); assert(disk("looked")[first] === false); assert.deepStrictEqual(disk(), before);   // Undo takes back this answer, and not the step before it
    page.key("x"); await page.idle(); assert(disk("looked")[first] === true && disk()[first] === "Not a bat");
    page.click(page.$('[data-view="done"]')); for (const b of page.doc.querySelectorAll("[data-noise]")) if (page.run(`survey.clusters.find(c => c.id === ${b.dataset.noise}).passes`).includes(first)) { page.click(b); break; }
    await page.idle(); const all = disk(), seen = disk("looked"), changed = all.findIndex((l, i) => l !== before[i]);   // the same label once more for the whole group: what was an answer stays one
    assert(all[first] === "Not a bat" && seen[first] === true && changed >= 0 && !seen[changed], JSON.stringify([all, seen]));
    const steps = page.run("undo.length"), again = page.doc.querySelectorAll(".cluster").find(x => x.querySelector(`[data-pick="${changed}"]`)); assert(/Undo/.test(page.message));
    page.click(again.querySelector("[data-noise]")); await page.idle(); assert(/Labelled/.test(page.message) && !/Undo/.test(page.message) && page.run("undo.length") === steps);   // nothing changed, so there is nothing to take back
    assert.deepStrictEqual([disk(), disk("looked")], [all, seen]);
    const box = page.doc.querySelectorAll(".cluster").find(x => x.querySelector(`[data-pick="${changed}"]`));   // one single pass put right there is an answer
    for (const b of box.querySelectorAll("[data-pick]")) if (+b.dataset.pick !== changed && b.checked) page.click(b);
    page.click(page.doc.querySelectorAll(".cluster").find(x => x.querySelector(`[data-pick="${changed}"]`)).querySelector("[data-unknown]")); await page.idle();
    assert(/^Unknown/.test(disk()[changed]) && disk("looked")[changed] === true && disk("looked")[first] === true, JSON.stringify([disk(), disk("looked")]));
  },

  async every_button_can_be_reached_with_tab({ page }) {
    const reached = new Set();
    for (let n = 0; n < 60; n++) { page.key("Tab"); reached.add(page.focus); }
    const all = page.doc.querySelectorAll("button, input, select").filter(b => !b.disabled && !b.closest("[hidden]"));
    assert(all.length > 15 && all.every(b => reached.has(b)), all.filter(b => !reached.has(b)).map(b => page.name(b)).join());
    page.tabTo("[id=autoplay]"); page.key(" ");
    assert(page.$("#autoplay").checked && !page.doc.played.length);
  },

  async a_typed_name_is_never_replaced_by_the_suggestion({ page, disk }) {
    const id = page.pass, before = disk();
    page.key("/"); page.type("Kerivoula papillosa"); page.key("Tab"); page.key("Enter"); await page.idle();
    assert.deepStrictEqual(disk(), before);          // neither the suggestion nor the button behind the field
    assert(page.focus.id === "qtype" && page.focus.value === "Kerivoula papillosa" && /Kerivoula papillosa/.test(page.message), page.message);
    for (const key of ["Enter", "n", "1", "s", "Backspace"]) {   // the same after a click beside everything
      page.click(page.$(".scope")); assert(!page.focus);
      page.key(key); await page.idle();
      assert(disk()[id] === null && page.pass === id && page.focus.id === "qtype", key);
    }
    page.key("Tab"); page.key(" "); await page.idle();     // to hear it again, perhaps
    assert(disk()[id] === null && page.focus.id === "qtype");
    page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], "Kerivoula papillosa");
    const next = page.pass, offered = page.offered;   // Esc: forget what was typed, then Enter confirms again
    page.key("/"); assert.strictEqual(page.focus.value, ""); page.type("Keri"); page.key("Escape"); page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[next], offered);
  },

  async mouse_and_keyboard_together({ page, disk }) {
    let id = page.pass, offered = page.offered;
    page.click("Play, slowed down 10x"); assert.strictEqual(page.doc.played.length, 1);
    page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], offered);
    page.click("Skip"); id = page.pass; offered = page.offered; page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], offered);
    page.click(page.$("#autoplay").up); assert(page.$("#autoplay").checked);   // the words beside the tick box
    const played = page.doc.played.length; page.key(" ");
    assert(page.$("#autoplay").checked && page.doc.played.length === played + 1);
    page.click("GUANO copies"); await page.idle(); id = page.pass; offered = page.offered; page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], offered);
    id = page.pass; page.key("/"); page.type("Kerivoula"); page.click("Play, slowed down 10x"); page.type(" papillosa"); page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], "Kerivoula papillosa");   // listening again in the middle of a name
    id = page.pass; offered = page.offered; page.key("/"); page.click("Play, slowed down 10x"); page.key("Enter"); await page.idle();
    assert.strictEqual(disk()[id], offered);                 // nothing typed: Enter confirms
  },

  async what_listen_learns_meanwhile_disturbs_nobody({ page, disk }) {
    await ask({ slow: .3 });
    page.key("Enter"); let id = page.pass;
    page.tabTo("Not a bat"); await page.idle();   // the answer to the first label draws the screen anew
    assert.strictEqual(page.focus && page.name(page.focus), "Not a bat");
    page.key("Enter"); id = [id, page.pass];
    page.key("/"); page.type("Kerivoula papillosa"); page.key("Tab"); await page.idle();
    assert(page.$("#qtype").value === "Kerivoula papillosa" && page.name(page.focus) === "Not in my library");
    page.key("Enter"); page.key("Enter"); await page.idle();
    assert.deepStrictEqual(id.map(i => disk()[i]), ["Not a bat", "Kerivoula papillosa"]);
    assert.strictEqual(page.$("#qtype").value, "");
    page.click(page.$('[data-view="todo"]')); const [a, b] = page.doc.querySelectorAll(".cluster").map(c => c.querySelector("[data-input]").dataset.input);
    page.click(page.$(`[data-noise="${a}"]`));   // a name half typed for one group, while another one is being saved
    page.$(`[data-input="${b}"]`).focus(); page.type("Rhinolophus affinis"); page.key("Tab"); await page.idle();
    assert.strictEqual(page.$(`[data-input="${b}"]`).value, "Rhinolophus affinis");
    assert.strictEqual(page.focus?.dataset.label, b);
  },

  async a_key_held_down_gives_one_label({ page, disk }) {
    const n = () => disk().filter(Boolean).length;
    for (const key of ["Enter", "1", "n", "x"]) {
      const before = n(); page.key(key, { times: 16 }); await page.idle();
      assert.strictEqual(n(), before + 1, key);
    }
    const before = n();
    page.tabTo("Not a bat"); page.key("Enter", { times: 16 }); await page.idle();
    assert.strictEqual(n(), before + 1);
    page.tabTo("GUANO copies"); page.log = []; page.key("Enter", { times: 16 }); await page.idle(); assert.strictEqual(page.log.length, 1);
    page.key("/", { times: 9 }); assert.strictEqual(page.$("#qtype").value, "");
    page.type("Kerivoula papillosa"); page.key("Enter", { times: 16 }); await page.idle();
    assert.strictEqual(n(), before + 2);
    page.key("z", { ctrl: true, times: 16 }); await page.idle();
    assert.strictEqual(n(), before + 1);
    const at = page.run("Q.pos"); page.key("s", { times: 3 }); assert.strictEqual(page.run("Q.pos"), at + 3);
    page.key("ArrowLeft", { times: 2 }); assert.strictEqual(page.run("Q.pos"), at + 1);
  },

  async the_last_screen_counts_what_has_no_label({ page, disk }) {
    page.key("Enter"); await page.idle();
    for (let n = 0; n < 9; n++) page.key("s");
    assert.strictEqual(page.pass, null);
    assert(/9 passes still have no label/.test(page.text) && !/Everything is reviewed/.test(page.text), page.text);
    page.key("ArrowLeft"); assert(page.pass !== null);
    page.key("s"); page.click("Go through them again");
    for (let n = 0; n < 8; n++) { page.key("Enter"); await page.idle(); }
    page.broken = true; page.key("Enter"); await page.idle(); page.broken = false;   // this one could not be saved
    assert(/1 pass still has no label/.test(page.text) && /Could not save/.test(page.message), page.text);
    page.click("Go through them again"); page.key("Enter"); await page.idle();
    assert(disk().every(Boolean) && /Everything is reviewed/.test(page.text), page.text);
  },

  async reviewed_shows_every_reviewed_pass_and_no_other({ page, disk }) {   // it stayed empty until a whole group was done
    const id = page.pass; page.key("x"); await page.idle();
    const now = disk(), picks = c => c.querySelectorAll("[data-pick]").map(b => +b.dataset.pick), known = now.flatMap((l, i) => l ? [i] : []);
    assert(page.run("survey").clusters.some(c => c.passes.includes(id) && c.passes.some(i => !now[i])), "the rest of its group is still open");
    page.click(page.$('[data-view="done"]'));
    assert.deepStrictEqual(picks(page.doc).sort((a, b) => a - b), known);
    const c = page.doc.querySelectorAll(".cluster").find(c => picks(c).includes(id)), its = picks(c);
    assert(c.querySelector(".meta").textContent.startsWith(its.length === 1 ? "1 pass " : `${its.length} passes `), c.querySelector(".meta").textContent);
    c.querySelector("[data-input]").value = "Rhinolophus affinis"; page.click(c.querySelector("[data-label]")); await page.idle();
    assert.deepStrictEqual(disk(), now.map((l, i) => its.includes(i) ? "Rhinolophus affinis" : l), "its buttons change what stands there, and not the rest of the group");
  },

  async a_sound_starts_quietly_and_obeys({ page }) {   // it could not be stopped, and it was as loud as a file can be
    const doc = page.doc, player = page.$("#player"), big = () => page.$(".playbig").textContent, PLAY = "\u25B6", PAUSE = "\u275A\u275A";
    assert(!page.$("#sound").hidden && page.$("#seek").disabled, "the volume can be set before anything sounds"); page.click(page.$(".playbig"));
    assert(doc.played.length === 1 && player.volume <= .25 && big() === PAUSE && !page.$("#seek").disabled, big());
    player.duration = 20; player.currentTime = 7; player.ontimeupdate(); assert.strictEqual(page.$("#clock").textContent, "0:07 / 0:20");
    page.key(" "); assert(doc.stopped === 1 && doc.played.length === 1 && big() === PLAY, "the same key again pauses it");
    page.key(" "); assert(doc.played.length === 2 && player.currentTime === 7, "and it goes on from there");
    page.$("#seek").value = "15"; doc.fire(page.$("#seek"), "input"); assert.strictEqual(player.currentTime, 15);
    page.click(page.$("#again")); assert(player.currentTime === 0 && doc.played.length === 2);
    player.onended(); assert(big() === PLAY && !page.$("#seek").disabled); page.click(page.$("#pause")); assert(doc.played.length === 3 && big() === PAUSE);
    page.key("Escape"); assert(doc.stopped === 2 && big() === PLAY && page.$("#seek").disabled && page.$("#clock").textContent === "0:00 / 0:00");
    page.key(" "); page.key("s"); assert(doc.stopped === 3 && page.$("#seek").disabled, "the sound of a pass that has left the screen goes on");
    page.click(page.$('[data-view="todo"]')); const [a, b] = doc.querySelectorAll("button[data-play]");
    page.click(a); page.click(b); assert(doc.played.length === 6 && a.textContent === PLAY && b.textContent === PAUSE, "one sound at a time");
    page.$("#volume").value = "80"; doc.fire(page.$("#volume"), "input"); assert(Math.abs(player.volume - .64) < 1e-9, player.volume);
    assert(player.playbackRate === 1); page.$("#speed").value = "20"; doc.fire(page.$("#speed"), "change");
    assert(player.playbackRate === .5 && player.preservesPitch === false, "twice as slow has to sound lower too"); page.click(page.$('[data-view="quick"]'));
    assert.strictEqual(page.$(".playbig").title, "Play, slowed down 20x (Space)");
    page.click(page.$(".playbig")); assert(player.playbackRate === .5, "the next sound keeps the speed"); page.click(page.$('[data-view="todo"]')); page.click(page.$("button[data-play]"));
    page.run("showStart()"); assert(!page.run("sounding") && page.$("#sound").hidden);
    const some = await fetch(`${page.base}/media/${b.dataset.play}.wav`, { headers: { Range: "bytes=100-199" } });   // without this the slider cannot jump
    assert(some.status === 206 && /^bytes 100-199\/\d+$/.test(some.headers.get("content-range")) && (await some.arrayBuffer()).byteLength === 100, some.status);
  },

  async a_recording_that_is_gone_keeps_its_picture({ page, folder }) {   // the big one can no longer be drawn, and a hole stood in its place
    const last = page.run("survey").passes.at(-1); fs.rmSync(path.join(folder, last.file));
    const r = await fetch(`${page.base}/big/${last.id}.png`); assert(r.status === 200 && r.headers.get("content-type") === "image/png", r.status);
  },

  async undo_takes_back_what_it_speaks_of({ page, disk }) {
    page.click(page.$('[data-view="todo"]'));
    const c = page.$(".cluster"), group = c.querySelectorAll("[data-pick]").map(b => +b.dataset.pick), before = disk();
    c.querySelector("[data-input]").value = "Rhinolophus affinis"; page.click(c.querySelector("[data-label]")); await page.idle();
    assert(group.every(i => disk()[i]) && /^Labelled \d passes as Rhinolophus affinis/.test(page.message), page.message);
    page.click(page.$('[data-view="quick"]')); const id = page.pass; page.key("x"); await page.idle();
    assert(!page.$("#toast .undo") || !page.message, "the message about the group still offers Undo");
    page.key("z", { ctrl: true }); await page.idle();
    assert(disk()[id] === null && page.pass === id && group.every(i => disk()[i]));
    page.key("z", { ctrl: true }); await page.idle();
    assert.deepStrictEqual(disk(), before);
    page.click(page.$('[data-view="todo"]')); const again = page.$(".cluster");
    page.click(again.querySelector("[data-noise]")); await page.idle(); page.click("Undo"); await page.idle();
    assert.deepStrictEqual(disk(), before);
  },

  async undo_right_after_other_labels({ page, disk }) {
    await ask({ slow: .2 });
    const a = page.pass; page.key("x"); const b = page.pass; page.key("x"); page.key("z", { ctrl: true }); const c = page.pass; page.key("n"); await page.idle();
    assert.deepStrictEqual([a, b, c].map(i => disk()[i]), ["Not a bat", null, "Unknown (not in library)"]);
    page.key("z", { ctrl: true }); page.key("/"); page.type("Kerivoula"); await page.idle(); page.type(" papillosa");   // the answer comes while a name is typed
    assert(page.focus && page.focus.value === "Kerivoula papillosa" && /Undone/.test(page.message)); page.key("Escape");
    assert.deepStrictEqual([a, b, c].map(i => disk()[i]), ["Not a bat", null, null]);
    page.key("n"); await page.idle(); page.key("z", { ctrl: true }); await page.idle();
    page.broken = true; page.key("s"); page.key("x"); await page.idle(); page.broken = false;   // never saved: nothing to take back there
    page.key("z", { ctrl: true }); await page.idle();
    assert.deepStrictEqual([a, b, c].map(i => disk()[i]), [null, null, null]);
  },

  async group_labels_wait_in_line_like_the_others({ page, folder, disk }) {
    await ask({ slow: .2 });
    const label = (n, name) => { const c = page.doc.querySelectorAll(".cluster")[n]; c.querySelector("[data-input]").value = name; page.click(c.querySelector("[data-label]")); return c.querySelectorAll("[data-pick]").map(b => +b.dataset.pick).filter(i => !before[i]); };
    const before = disk(), inLine = urls => {
      assert.deepStrictEqual(page.log.map(r => r.url), urls); assert(page.log.every(r => r.alone), "two requests at once"); page.log = [];
    };
    page.click(page.$('[data-view="todo"]'));
    const one = label(0, "Rhinolophus affinis"); await page.until(() => page.running);   // the first is on its way
    const two = label(1, "Kerivoula papillosa");
    page.click("Open another survey"); page.click("Scan recordings"); await page.until(() => page.log.some(r => r.url === "/api/open")); await page.idle();
    inLine(["/api/label", "/api/label", "/api/open"]);
    const want = before.map((l, i) => one.includes(i) ? "Rhinolophus affinis" : two.includes(i) ? "Kerivoula papillosa" : l);
    assert.deepStrictEqual(disk(), want); assert.deepStrictEqual(page.run("survey.passes.map(p => p.label)"), want);
    const agree = page.$("[data-agree]"); assert(agree); page.click(agree);
    page.click("Export"); await page.until(() => /activity\.csv/.test(page.text));
    inLine(["/api/label", "/api/export"]);
    const [head, ...rows] = fs.readFileSync(path.join(folder, "WildWard results", "passes.csv"), "utf8").trim().split(/\r?\n/).map(l => l.split(","));
    const reviewed = rows.filter(r => r[head.indexOf("reviewed")] === "yes").length;
    assert.strictEqual(reviewed, disk().filter(Boolean).length); assert(reviewed > want.filter(Boolean).length);
  },

  async closing_the_window_hands_over_group_labels({ page, disk }) {
    await ask({ slow: .3 });
    const open = disk().flatMap((l, i) => l ? [] : [i]);
    page.click(page.$('[data-view="todo"]'));
    for (const c of page.doc.querySelectorAll(".cluster")) { page.click(c.querySelector("[data-noise]")); await page.until(() => page.running); }   // the first is on its way, the others wait
    const asked = fs.readFileSync(path.join(ROOT, "run.py"), "utf8").match(/waiting = "(.*)"/);   // what the app's own window asks the page before it closes
    if (asked) {
      const held = page.run(asked[1]);
      assert(held.survey === page.run("survey.id") && held.labels.every(l => l === "Not a bat") && held.looked.every(l => l === false)); assert.deepStrictEqual([...held.passes].sort((a, b) => a - b), open);
    }
    page.close();
    await page.until(() => disk().every(Boolean), 5000); await page.left; assert(!disk("looked").some(Boolean));
  },

  async nothing_is_drawn_over_another_screen({ page, folder, disk }) {
    await ask({ slow: .3 });
    let id = page.pass; page.key("x"); page.click("Open another survey"); const f = page.$("#f"); f.value = folder + "/";
    page.click("Scan recordings"); await page.until(() => page.log.some(r => r.url === "/api/open")); await page.idle();
    assert(page.log.at(-1).body.folder === folder + "/" && disk()[id] === "Not a bat" && page.pass !== null);
    id = page.pass; page.key("x"); page.click("Reference library"); page.$("#rf").value = LIBRARY;
    page.click(page.$("#learn")); await page.until(() => page.log.some(r => r.url === "/api/reference")); await page.until(() => page.pass !== null);
    assert(disk()[id] === "Not a bat" && page.run("survey.reference.species") === 5);
    id = page.pass; page.key("x"); page.click("Reference library"); await page.idle(); assert(page.$("#rf"));
    page.click("Back to review"); assert.strictEqual(disk()[id], "Not a bat"); assert(page.pass !== null && page.pass !== id);
  },

  async bsg_bat_waits_for_the_labels({ page, folder, disk }) {
    await ask({ slow: .2 });
    const ids = ["x", "n", "x"].map(k => { const id = page.pass; page.key(k); return id; });
    page.click("Reference library"); page.$("#so").value = folder; page.click("Ask BSG-BAT");
    await page.until(() => page.log.some(r => r.url === "/api/second_opinion")); await page.until(() => page.pass !== null);
    assert.deepStrictEqual(ids.map(i => disk()[i]), ["Not a bat", "Unknown (not in library)", "Not a bat"]);
    assert(/Myotis daubentonii/.test(page.text));
  },

  async shortcuts_with_a_thai_keyboard({ page, disk }) {
    // [key as Thai types it, its place] -> what stands on the button
    const second = () => page.doc.querySelectorAll(".alt")[1].dataset.qlabel;
    for (const [key, code, want] of [["ื", "KeyN", () => "Unknown (not in library)"], ["ป", "KeyX", () => "Not a bat"], ["/", "Digit2", second]]) {
      const id = page.pass, label = want(); page.key(key, { code }); await page.idle();
      assert.strictEqual(disk()[id], label, code);
    }
    const id = page.pass; page.key("ห", { code: "KeyS" }); assert.notStrictEqual(page.pass, id);
    page.key("ผ", { code: "KeyZ", ctrl: true }); await page.idle(); assert.strictEqual(disk().filter(Boolean).length, 4);
    page.key("ฝ", { code: "Slash" }); assert.strictEqual(page.focus.id, "qtype"); page.key("Escape");
    // where the keys give Latin letters, the letter counts: B on Dvorak, Y on a Hungarian keyboard, / with Shift
    const before = disk(); page.key("b", { code: "KeyN" }); page.key("y", { code: "KeyZ", ctrl: true }); page.key("\"", { code: "Digit2", shift: true }); await page.idle();
    assert.deepStrictEqual(disk(), before);
    page.key("/", { code: "Digit3", shift: true }); assert.strictEqual(page.focus.id, "qtype");
  },

  async a_newcomer_is_offered_as_the_last_button({ page }) {
    page.click("Reference library"); page.$("#rf").value = LIBRARY; page.click(page.$("#learn")); await page.until(() => page.pass !== null);
    page.key("Enter"); await page.idle();   // a bat has been named here, so the third place is kept for one that has not
    const p = page.run("quickPass()"), shown = page.doc.querySelectorAll(".alt").map(b => b.dataset.qlabel), named = new Set(page.run("survey.passes.map(p => p.label)"));
    assert.strictEqual(p.top.length, 3); assert.deepStrictEqual(shown, p.top.map(t => t[0]).filter(l => l !== page.offered));
    assert(shown.length >= 2 && !named.has(shown.at(-1)), shown.join());
  },

  async agree_saves_the_genus_when_only_that_is_sure({ page, disk }) {
    page.run(`survey.known_species = ["Myotis muricola", "Hipposideros larvatus", "Rhinolophus affinis", "Kerivoula papillosa", "Taphozous melanopogon"];
      survey.passes.forEach(p => { if (!p.label) Object.assign(p, { suggestion: "Rhinolophus affinis", confidence: .5, genus: "Rhinolophus", genus_confidence: .9 }); })`);
    page.click(page.$('[data-view="todo"]')); assert(/probably Rhinolophus \(genus\)/.test(page.text), page.text.slice(0, 400));
    page.click("Agree: Rhinolophus"); await page.idle(); assert(disk().includes("Rhinolophus") && !disk().includes("Rhinolophus affinis"), disk().join());
  },

  async no_percentage_before_five_species_are_known({ page }) {
    page.run(`survey.known_species = ["Myotis muricola", "Myotis ater", "Hipposideros larvatus"]; Object.assign(survey.passes[${page.pass}], { suggestion: "Myotis ater", confidence: .57, genus: "Myotis", genus_confidence: .95 }); render()`);
    assert(/closest of the 3 species it knows: Myotis ater/.test(page.text) && !/9[45]%|57%/.test(page.text), page.text);
    page.run(`survey.known_species.push("Rhinolophus affinis", "Kerivoula papillosa"); render()`); assert(/suggests the genus/.test(page.text) && /95%/.test(page.text), page.text);
  },

  async a_clock_on_utc_is_said_before_anybody_exports({ page }) {
    const says = /3 recordings carry UTC time/, ctx = {};
    page.win.fetch = async (url, o) => {   // the server's survey, as if three recordings were on UTC
      const r = await page.fetch(url, o); if (url !== "/api/survey") return r;
      const s = await r.json(); return { status: 200, json: async () => ({ ...s, utc_files: 3, context: { ...s.context, survey: ctx, ...ctx }, notice: null }) };
    };
    await page.run("loadSurvey()"); assert(says.test(page.message), page.message);
    page.click("Export"); await page.idle(); assert(/activity\.csv/.test(page.text) && says.test(page.text), page.text);
    page.click("Sites & nights", page.$("#main")); assert.strictEqual(page.run("view"), "season");
    ctx.clock_h = 7; page.$("#toast").style.display = "none"; await page.run("loadSurvey()"); assert(!says.test(page.message), page.message);
    page.click("Export"); await page.idle(); assert(/activity\.csv/.test(page.text) && !says.test(page.text));
  },

  async more_kinds_than_colours_share_a_grey({ page }) {
    const got = page.run(`(() => { const n = [..."abcdefghijkl"], c = colours(n, g => n.indexOf(g)); return n.map(c); })()`);
    assert(new Set(got.slice(4)).size === 8 && new Set(got.slice(0, 4)).size === 1 && !got.slice(4).includes(got[0]), got.join());   // the rarest four share one
  },

  async what_is_hidden_is_hidden({ page }) {   // a display of its own on an element beats the browser's rule for [hidden]
    assert(/\[hidden\] *\{ *display: *none *!important/.test(fs.readFileSync(path.join(ROOT, "listen", "ui", "index.html"), "utf8")));
  },

  async files_that_were_not_read_are_counted_in_the_header({ page }) {
    assert(/2 files not read/.test(page.$("#folder").textContent), page.$("#folder").textContent);
    page.click("2 files not read"); assert(/a\.mp3\.mp3 files cannot be read yet/.test(page.text) && /b\.wav/.test(page.text), page.text);
  },

  async every_message_of_the_engine_is_translated({ page }) {
    const { texts } = await ask({ texts: true }), box = "Read every recording again (your labels are kept)", missing = [];
    assert(texts.length > 60, texts.length);
    for (const lang of ["id", "ms", "vi", "th", "fil", "hu"]) {
      page.run(`setLang("${lang}")`);
      const tr = page.run("tr"), tick = page.run("t")(box).split(" (")[0], known = s => page.run("I18N")[s]?.[lang] || page.run("EXTRA")[lang]?.[s];
      // not shown on the page: the log of a survey that opens at once, and answers to somebody who is not the page
      for (const s of texts.filter(s => !/^(Opened saved results for|not allowed|not found)/.test(s))) {
        const said = tr(s);
        if (said === s && !known(s)) { missing.push(`${lang}: ${s}`); continue; }
        assert(!/undefined|\{\d\}|\$\d/.test(said), said);
        assert.strictEqual((said.match(/7/g) || []).length, (s.match(/7/g) || []).length, `${lang}: ${said}`);   // nothing that was filled in is lost
        if (/Read every recording again|read every recording again/.test(s)) assert(said.toLowerCase().includes(tick.toLowerCase()), `${lang}: ${said} <- ${tick}`);
      }
      for (const [s, inside] of [["Reference library failed: No bat calls found in the reference library. Check the folder layout and time-expansion factor.", /bat calls/],
        ["This survey was read as time-expanded 10x. To change that, tick \"Read every recording again\": your labels are kept.", /expanded/]]) assert(!inside.test(tr(s)), tr(s));
    }
    assert(!missing.length, "no translation:\n  " + missing.join("\n  "));
  },

  async every_text_of_the_page_is_translated({ page }) {
    const html = fs.readFileSync(path.join(ROOT, "listen", "ui", "index.html"), "utf8"), I18N = page.run("I18N"), EXTRA = page.run("EXTRA");
    const used = [...html.matchAll(/\bt\(("(?:[^"\\]|\\.)*")/g)].map(m => JSON.parse(m[1])).concat([...html.matchAll(/data-t(?:-title)?="([^"$]+)"/g)].map(m => decode(m[1])));
    const holes = s => [...new Set(s.match(/\{\d\}/g))].sort().join();
    assert(used.length > 200);
    for (const lang of ["id", "ms", "vi", "th", "fil", "hu"]) {
      for (const s of used) assert(I18N[s]?.[lang] || EXTRA[lang]?.[s], `${lang}: no translation of "${s}"`);
      for (const [s, said] of [...Object.entries(I18N).map(([s, all]) => [s, all[lang]]), ...Object.entries(EXTRA[lang] || {})]) if (said) assert.strictEqual(holes(said), holes(s), `${lang}: ${said}`);
    }
  },

  async the_start_page_says_which_version_it_is({ page }) {   // after an update this is how somebody sees that it worked
    const version = fs.readFileSync(path.join(ROOT, "listen", "__init__.py"), "utf8").match(/__version__ = "(.+)"/)[1];
    page.run("showStart()"); assert(page.text.includes("Version " + version), page.text);
  },

  async every_screen_in_every_language({ page }) {
    for (const lang of page.run("Object.keys(LANGS)")) {
      page.run(`setLang("${lang}"); applyStatic()`);
      const look = what => assert(page.text.length > 40 && !/undefined|NaN|\[object|\{\d\}/.test(page.text), `${lang} ${what}: ${page.text}`);
      for (const v of ["quick", "todo", "all", "done", "night", "season"]) { page.click(page.$(`[data-view="${v}"]`)); look(v); }
      page.click(page.$('[data-view="quick"]')); while (page.pass !== null) page.key("s"); look("last screen");
      page.click(page.$("#refBtn")); look("library"); page.run("showStart()"); look("start"); page.run("chrome(true); render()");
    }
  },
};

(async () => {
  const py = spawn(PYTHON, ["-c", SERVER], { cwd: ROOT, stdio: ["pipe", "pipe", "inherit"], windowsHide: true, env: { ...process.env, PYTHONIOENCODING: "utf-8" } });
  process.on("exit", () => py.kill());
  const lines = require("readline").createInterface({ input: py.stdout })[Symbol.asyncIterator]();
  const line = async () => { const { value, done } = await lines.next(); if (done) throw new Error("the server did not start: " + PYTHON); return JSON.parse(value); };
  ask = async what => { py.stdin.write(JSON.stringify(what) + "\n"); return line(); };
  py.stdin.on("error", () => { });
  const { port, library } = await line(), only = process.argv.slice(2);
  LIBRARY = library;
  let failed = 0, stumbled = null;
  process.on("unhandledRejection", e => { stumbled = e; });   // an error in the page's own script, which a user would only notice by nothing happening
  for (const [name, test] of Object.entries(TESTS)) {
    if (only.length && !only.some(o => name.includes(o))) continue;
    let page; stumbled = null;
    try {
      const { folder } = await ask({ open: name, night: /real_night/.test(name), extra: name.startsWith("files_") ? ["a.mp3", "b.wav"] : [] });
      page = await Page.open(`http://127.0.0.1:${port}`);
      const disk = (what = "label", tries = 99) => {   // the labels as they are saved; for an instant, while the server swaps the file, there is none
        try { return JSON.parse(fs.readFileSync(path.join(folder, ".wildward", "survey.json"), "utf8")).passes.map(p => what === "looked" ? !!p[what] : p[what]); } catch (e) { if (!tries) throw e; return disk(what, tries - 1); }
      };
      await test({ page, folder, disk }); await page.idle();
      if (stumbled) throw stumbled;
      console.log("ok ", name);
    } catch (e) { failed++; console.log("FAILED ", name, "\n   ", e.message.split("\n").slice(0, 14).join("\n    "), "\n   ", (e.stack.match(/test_page\.js:\d+/g) || []).slice(0, 3).join(" < ")); }
    if (page) { await page.idle(); page.quit(); }
  }
  py.stdin.end();
  await new Promise(r => py.on("exit", r));
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
