"use strict";
// The dashboard: plain JS, no build step. The address decides what is shown:
//   #new   #task=<id>   #lessons   #scorecard
// The page polls the API and only touches the parts that changed, so opened details,
// selected text and the scroll position survive an update.

const $ = (s) => document.querySelector(s);
const el = (tag, cls, ...kids) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.append(...kids.filter((k) => k != null).map((k) => (k instanceof Node ? k : String(k))));
  return e;
};
const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs, ...kids) {
  const e = document.createElementNS(SVG, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  e.append(...kids);
  return e;
}
const icon = (name, cls = "i") => svg("svg", { class: cls.includes("i ") || cls === "i" ? cls : "i " + cls, "aria-hidden": "true" }, svg("use", { href: "#i-" + name }));

// ---- small helpers -----------------------------------------------------------
const now = () => Date.now() / 1000;
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const oneLine = (s, n = 200) => { s = String(s ?? "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; };
const bullets = (xs) => xs.map((x) => "• " + x).join("\n");
const numbered = (xs) => xs.map((x, i) => `${i + 1}. ${x}`).join("\n");
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
const day = (ts) => new Date(ts * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
const isToday = (ts) => new Date(ts * 1000).toDateString() === new Date().toDateString();
const when = (ts) => (isToday(ts) ? clock(ts) : `${day(ts)}, ${clock(ts)}`);
function dur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return s + "s";
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}
const store = {  // localStorage can be blocked; preferences are not worth an error
  get(k) { try { return localStorage.getItem("harness." + k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem("harness." + k, v); } catch { /* ignore */ } },
};

class ApiError extends Error {}
async function api(path, body) {
  const r = await fetch(path, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = data.detail;
    throw new ApiError(Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || r.statusText);
  }
  return data;
}
const problem = (e) => (e instanceof ApiError ? e.message : "Can't reach the harness. Is \"harness serve\" still running?");

const STATUS_WORD = { succeeded: "Succeeded", failed: "Failed", running: "Running", paused: "Paused" };
function statusIcon(s) {
  if (s === "succeeded") return icon("check", "st ok");
  if (s === "failed") return icon("x", "st bad");
  if (s === "paused") return icon("pause", "st paused");
  return el("span", "st " + (s === "running" ? "run" : "todo"));
}
function pair(actor) {
  return svg("svg", { class: "pair small" + (actor ? " on-" + actor : ""), viewBox: "0 0 32 32", "aria-hidden": "true" },
    svg("path", { d: "M10 21 22 11" }), svg("circle", { class: "c", cx: 10, cy: 21, r: 7 }), svg("circle", { class: "a", cx: 22, cy: 11, r: 7 }));
}
function ticking(since, cls) {  // a duration that counts up by itself
  const t = el("time", cls, dur(now() - since));
  t.dataset.since = since;
  return t;
}
setInterval(() => { for (const t of document.querySelectorAll("[data-since]")) t.textContent = dur(now() - t.dataset.since); }, 1000);

/** Practice tasks carry their id in the goal; show that instead of the boilerplate. */
function titleOf(goal) {
  const m = goal.match(/^\[practice: ([^\]]+)\]/);
  return m ? "Practice: " + m[1] : oneLine(goal, 120);
}

// ---- a little Markdown (built as DOM nodes, so nothing in a result can run) -------
function inline(text) {
  const out = [], re = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"'）。，、]+[^\s<>"'）。，、.,;:!?)\]])/g;
  let at = 0, m;
  while ((m = re.exec(text))) {
    out.push(text.slice(at, m.index));
    if (m[1]) out.push(el("code", "", m[1]));
    else if (m[2]) out.push(el("strong", "", m[2]));
    else { const a = el("a", "", m[3] || m[5]); a.href = m[4] || m[5]; a.target = "_blank"; a.rel = "noreferrer"; out.push(a); }
    at = re.lastIndex;
  }
  out.push(text.slice(at));
  return out;
}
function markdown(src) {
  const box = el("div", "prose"), lines = String(src ?? "").replace(/\r/g, "").split("\n");
  let para = [], list = null;
  const flush = () => { if (para.length) box.append(el("p", "", ...inline(para.join("\n")))); para = []; };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let m;
    if (/^\s*```/.test(line)) {
      flush(); list = null;
      const code = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i]);
      box.append(el("pre", "", code.join("\n")));
    } else if ((m = line.match(/^#{1,6}\s+(.*)/))) {
      flush(); list = null; box.append(el("h3", "", ...inline(m[1])));
    } else if ((m = line.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)/))) {
      flush();
      const tag = m[1] ? "OL" : "UL";
      if (!list || list.tagName !== tag) { list = el(tag); if (m[1]) list.start = +m[1]; box.append(list); }
      list.append(el("li", "", ...inline(m[2])));
    } else if (!line.trim()) { flush(); if (!/^\s*(?:[-*•]|\d+[.)])\s/.test(lines[i + 1] || "")) list = null; }
    else if (list && /^\s+/.test(line)) list.lastChild.append(" ", ...inline(line.trim()));
    else { list = null; para.push(line); }
  }
  flush();
  return box;
}
/** File evidence: colour the diff lines, leave the rest alone. */
function diffBlock(text) {
  const pre = el("pre");
  let mode = "";
  // the opening lines list every file and are written for Claude; the row already names them
  const at = text.indexOf("\n\n--- ");
  if (at >= 0) text = text.slice(at + 2);
  for (const line of text.split("\n")) {
    if (/^--- (diff|content) of /.test(line)) { mode = line.startsWith("--- diff") ? "diff" : ""; pre.append(el("span", "file", line.replace(/^--- (diff|content) of /, ""))); continue; }
    if (mode === "diff" && /^(--- before|\+\+\+ after|@@ )/.test(line)) continue;
    if (mode === "diff" && line[0] === "+") pre.append(el("span", "add", line));
    else if (mode === "diff" && line[0] === "-") pre.append(el("span", "del", line));
    else pre.append(line + "\n");
  }
  return pre;
}

// ---- what each logged event says ----------------------------------------------------
const WHO = { orchestrator: "claude", executor: "agy", harness: "harness" };
const WHO_NAME = { claude: "Claude", agy: "Antigravity", harness: "Harness" };

function checkSpec(c) { return c ? `\n  check: ${c.kind} ${c.kind === "forbid" ? `/${c.pattern}/ in ${c.glob.join(", ")}` : c.path} (${c.message})` : ""; }

/** One event as {label, text, detail, bad}; null for events shown some other way. */
function describe(e) {
  const p = e.payload;
  switch (e.phase) {
    case "task_start": case "task_end": return null;
    case "resume": return { label: "Resumed" };
    case "propose": return {
      label: p.kind === "split" ? `Planned ${plural(p.subgoals.length, "step")}` : "Planned the work", text: p.approach,
      detail: (p.kind === "split" ? "Steps:\n" + numbered(p.subgoals) : "Instructions for Antigravity:\n" + p.instructions)
        + "\n\nDone when:\n" + bullets(p.success_criteria) };
    case "probe_send": return p.follow_up
      ? { label: "Sent back to Antigravity", text: p.follow_up }
      : { label: p.attempt > 1 ? "Sent to Antigravity again" : "Sent to Antigravity", detail: p.prompt, snip: p.prompt };
    case "probe_result": return { label: p.is_error ? "Antigravity hit an error" : "Antigravity replied", detail: p.output, snip: p.output, bad: p.is_error };
    case "evidence": {
      const all = [...p.added, ...p.modified, ...p.deleted];
      return { label: all.length ? `${plural(all.length, "file")} changed` : "No files changed", snip: all.join(", "), diff: all.length ? p.text : null };
    }
    case "gate": {
      const fails = p.results.filter((r) => !r.passed);
      return { label: p.passed ? "Automatic checks passed" : "Automatic checks found a problem", bad: !p.passed,
        text: p.passed ? `${plural(p.results.length, "check")} on ${plural(p.changed.length, "changed file")}` : fails.map((r) => r.message).join("\n"),
        detail: p.results.map((r) => `${r.passed ? "pass" : "FAIL"}  ${r.message}${r.hits.length ? "\n      " + r.hits.join("\n      ") : ""}`).join("\n")
          + (p.changed.length ? "\n\nChanged files:\n" + p.changed.join("\n") : "") };
    }
    case "verify": return { label: p.passed ? "Verify command passed" : p.exit == null ? "Verify command timed out" : "Verify command failed",
      bad: !p.passed, snip: p.command, detail: `$ ${p.command}\n${p.output}${p.exit == null ? "" : `\n[exit ${p.exit}]`}` };
    case "check": return p.passed ? { label: "Accepted", text: p.summary }
      : { label: "Not there yet", bad: true, text: p.feedback || p.summary, detail: p.feedback && p.summary ? "So far:\n" + p.summary : null };
    case "compose": return { label: p.passed ? "Put the results together" : "Put the results together, with gaps", bad: !p.passed,
      text: p.passed ? p.result : p.gaps || p.result, detail: p.passed || !p.gaps ? null : p.result };
    case "replan": return { label: { continue: "Carried on after a problem", replace: "Changed the plan", stop: "Stopped here" }[p.action] || "Replanned", bad: p.action === "stop",
      text: p.reason, detail: (p.subgoals.length ? "New steps:\n" + numbered(p.subgoals) + "\n\n" : "") + "Because:\n" + p.problem };
    case "repair": return { label: "Final checks found problems, repairing", bad: true, detail: p.problem, snip: p.problem };
    case "retry": return { label: "Claude didn't answer, trying again", bad: true, text: p.error };
    case "paused": return { label: "Paused", bad: true, text: p.error };
    case "error": return { label: "Error", bad: true, text: p.error };
    case "recall": return { label: `Recalled ${plural(p.lessons.length, "lesson")}`, text: bullets(p.lessons.map((l) => l.text)), snip: p.lessons.map((l) => l.text).join(" ") };
    case "grade": return { label: p.passed ? "Graded: pass" : "Graded: fail", bad: !p.passed, detail: p.notes,
      text: p.passed === p.self_passed ? "Agrees with the team's own check." : p.passed ? "The team thought it failed, but it passed." : "The team thought it passed, but it failed." };
    case "reflect": return { label: "Looked back on the task", text: p.summary,
      detail: [p.went_well.length && "Went well:\n" + bullets(p.went_well), p.went_wrong.length && "Went wrong:\n" + bullets(p.went_wrong)].filter(Boolean).join("\n\n") };
    case "update": {
      const a = p.applied, parts = [];
      for (const [k, w] of [["add", "added"], ["reinforce", "reinforced"], ["revise", "revised"], ["retire", "retired"], ["promote", "turned into a check"], ["demote", "no longer a check"]])
        if ((a[k] || []).length) parts.push(`${a[k].length} ${w}`);
      const refused = (a.skipped || []).filter((x) => x.why);
      return { label: parts.length ? "Updated the lessons" : "No lessons changed", snip: parts.join(", "),
        detail: [...p.ops.map((o) => `${o.action}${o.lesson_id ? " " + o.lesson_id : ""}: ${o.text || ""}${checkSpec(o.check)}${o.reason ? "\n  why: " + o.reason : ""}`),
          refused.length && "Not applied:\n" + bullets(refused.map((x) => `${x.action} ${x.lesson_id || ""}: ${x.why}`))].filter(Boolean).join("\n\n") };
    }
    case "auto_retire": return { label: "Retired lessons that weren't helping", text: p.lessons.join(", ") };
    default: return { label: e.phase, detail: JSON.stringify(p, null, 2) };
  }
}

function eventRow(e, said) {
  const d = describe(e);
  if (!d) return null;
  if (e.phase === "propose" && said === true) d.text = "";  // its text is already shown as prose above
  const who = WHO[e.actor] || "harness";
  const dot = el("span", "dot " + who);
  dot.title = WHO_NAME[who];
  const t = el("time", "", clock(e.ts));
  t.title = new Date(e.ts * 1000).toLocaleString();
  const head = [dot, el("span", "label", d.label), el("span", "snip", oneLine(d.snip ?? d.text)), t];
  if (!d.text && !d.detail && !d.diff) return el("div", "row flat" + (d.bad ? " bad" : ""), ...head);
  const row = el("details", "row" + (d.bad ? " bad" : ""), el("summary", "", ...head, icon("chevron", "chev")));
  remember(row, "e" + e.id, false, () => {
    const body = el("div", "body");
    if (d.text) body.append(el("p", "", d.text));
    if (d.diff) body.append(diffBlock(d.diff));
    if (d.detail && d.detail !== d.text) body.append(el("pre", "", d.detail));
    row.append(body);
  });
  return row;
}

// What the person opened or closed, so a redraw keeps it. `fill` builds the body on first open.
const opened = new Map();
function remember(details, key, byDefault, fill) {
  let filled = false;
  const ensure = () => { if (!filled && fill) { filled = true; fill(); } };
  details.open = opened.get(key) ?? byDefault;
  if (details.open) ensure();
  details.querySelector("summary").addEventListener("click", () => {
    opened.set(key, !details.open);
    ensure();
    // reading something inside a step: don't fold the step away when it finishes
    const step = details.parentElement?.closest(".step");
    if (step) opened.set(step.dataset.key, true);
  });
}

// ---- state and polling ---------------------------------------------------------------
let config = null, tasks = [], page = "home", cur = null, timer = null, scoreRunning = false, polling = 0;
const drawn = {};  // last data each area was drawn from
function changed(area, data) {
  const s = JSON.stringify(data);
  if (drawn[area] === s) return false;
  drawn[area] = s;
  return true;
}

function route() {
  const m = location.hash.match(/^#task=(\w+)/);
  const next = m ? "task" : location.hash === "#lessons" ? "lessons" : location.hash === "#scorecard" ? "score" : "home";
  if (m && cur?.id !== m[1]) {
    cur = { id: m[1], task: null, nodes: [], events: [], lastId: 0, blocks: new Map(), fresh: true };
    $("#task").replaceChildren();
    $("#panel").replaceChildren();
    delete drawn.panel;
    opened.clear();
  }
  const moved = next !== page || !!m;
  page = next;
  for (const s of ["home", "task", "lessons", "score"]) $("#" + s).hidden = s !== page;
  for (const a of document.querySelectorAll(".nav")) mark(a, a.dataset.page === page);
  if (moved) $("#scroller").scrollTop = 0;
  if (narrow()) sidebar(false);
  overview();
  drawTasks();
  heading();
  if (page === "home" && !narrow()) $("#goal").focus();
  refresh();
}
function mark(a, on) { a.classList.toggle("on", on); if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); }
function heading() {
  const t = page === "task" ? cur?.task : null;
  $("#title").textContent = t ? titleOf(t.goal) : "";
  const state = t && t.status !== "succeeded" ? STATUS_WORD[t.status] + ": " : "";
  document.title = t ? state + titleOf(t.goal) : { lessons: "Lessons", score: "Scorecard" }[page] || "Harness";
}

async function refresh() {
  clearTimeout(timer);
  const turn = ++polling;  // a newer refresh makes this one's answer out of date
  const stale = () => turn !== polling;
  try {
    const list = await api("/api/tasks");
    if (stale()) return;
    tasks = list;
    if (!config) await loadConfig();
    drawTasks();
    if (page === "task") {
      const c = cur;
      try {
        const d = await api(`/api/tasks/${c.id}?after=${c.lastId}`);
        if (stale()) return;
        c.task = d.task; c.nodes = d.nodes;
        c.events.push(...d.events);
        if (d.events.length) c.lastId = d.events[d.events.length - 1].id;
        drawTask();
      } catch (e) {
        if (!(e instanceof ApiError)) throw e;
        $("#task").replaceChildren(el("div", "blank", "This task isn't in the log of the harness you are running. Pick another one from the sidebar."));
      }
    } else if (page === "lessons") {
      const data = await Promise.all([api("/api/lessons"), api("/api/checks")]);
      if (stale()) return;
      if (changed("lessons", data)) drawLessons(...data);
    } else if (page === "score") {
      const card = await api("/api/scorecard");
      if (stale()) return;
      scoreRunning = card.running;
      if (changed("score", card)) drawScorecard(card);
    }
    $("#offline").hidden = true;
  } catch (e) {
    if (stale()) return;
    console.error(e);
    $("#offline").hidden = e instanceof ApiError;
  }
  const busy = (page === "task" && cur.task && (cur.task.status === "running" || learning())) || (page === "score" && scoreRunning);
  timer = setTimeout(refresh, busy ? 1200 : 4000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

async function loadConfig() {
  config = await api("/api/config");
  const line = (who, name, val) => el("div", "", el("span", "who", el("span", "dot " + who), name), el("span", "val", val));
  $("#cfg").replaceChildren(line("claude", "Claude", `${config.model.replace(/^claude-/, "")}, ${config.effort} effort`),
    line("agy", "Antigravity", config.agy_configured ? "set up" : "not connected"));
  $("#cfg").title = "Log: " + config.db_path + (config.learn ? "" : "\nLearning is off");
  $("#model").textContent = config.model.replace(/^claude-/, "");
  if (!config.agy_configured) { $("#mock").checked = $("#mock").disabled = true; $("#agy-note").hidden = false; }
}

// ---- sidebar ------------------------------------------------------------------------
function drawTasks() {
  const sel = page === "task" ? cur?.id : null;
  if (!changed("tasks", [sel, new Date().toDateString(), tasks.map((t) => [t.id, t.status])])) return;
  const box = $("#tasks"), top = box.scrollTop, yesterday = new Date(Date.now() - 864e5).toDateString();
  box.replaceChildren();
  if (!tasks.length) box.append(el("p", "none", "Tasks you start show up here."));
  let group = null;
  for (const t of tasks) {
    const d = new Date(t.created_at * 1000).toDateString();
    const g = d === new Date().toDateString() ? "Today" : d === yesterday ? "Yesterday" : "Earlier";
    if (g !== group) box.append(el("h2", "", (group = g)));
    const a = el("a", "recent", el("span", "", titleOf(t.goal)));
    a.href = "#task=" + t.id;
    a.title = `${oneLine(t.goal, 300)}\n${STATUS_WORD[t.status]}, ${when(t.created_at)}`;
    if (t.status !== "succeeded") {  // success is the quiet case
      const s = statusIcon(t.status);
      s.setAttribute("role", "img"); s.removeAttribute("aria-hidden"); s.setAttribute("aria-label", STATUS_WORD[t.status]);
      a.append(s);
    }
    mark(a, t.id === sel);
    box.append(a);
  }
  box.scrollTop = top;
  $("#folders").replaceChildren(...[...new Set(tasks.filter((t) => t.cwd && !/^\[practice:/.test(t.goal)).map((t) => t.cwd))].map((c) => { const o = el("option"); o.value = c; return o; }));
}
const narrow = () => matchMedia("(max-width: 760px)").matches;
function sidebar(open) { $("#app").classList.toggle("side-off", !open); if (!narrow()) store.set("sidebar", open ? "1" : "0"); }
$("#side-close").onclick = () => { sidebar(false); $("#side-open").focus(); };
$("#side-open").onclick = () => { sidebar(true); $("#side-close").focus(); };
$("#scrim").onclick = () => sidebar(false);
const tight = () => matchMedia("(max-width: 1180px)").matches;
let panelOpen = !tight() && store.get("panel") !== "0";
function overview() {
  $("#panel-btn").hidden = page !== "task";
  $("#panel-btn").classList.toggle("on", panelOpen);
  $("#panel-btn").setAttribute("aria-expanded", panelOpen);
  $("#panel").hidden = page !== "task" || !panelOpen;
}
$("#panel-btn").onclick = () => { panelOpen = !panelOpen; if (!tight()) store.set("panel", panelOpen ? "1" : "0"); overview(); };
addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "b") { e.preventDefault(); sidebar($("#app").classList.contains("side-off")); }
  if (e.key === "Escape") {
    if (narrow() && !$("#app").classList.contains("side-off")) sidebar(false);
    else if (tight() && panelOpen) { panelOpen = false; overview(); }
  }
});

// ---- one task -----------------------------------------------------------------------
/** Is Claude still writing down what the team learned? (That happens after the task has ended.) */
function learning() {
  const last = cur?.events[cur.events.length - 1];
  return !!last && !!config?.learn && ["task_end", "auto_retire", "reflect"].includes(last.phase) && now() - last.ts < 900;
}

/** Who has the work right now, and what they are doing. */
function activity(last) {
  const p = last.payload;
  switch (last.phase) {
    case "probe_send": return ["agy", p.follow_up ? "Antigravity is fixing it" : "Antigravity is working"];
    case "propose": return p.kind === "split" ? ["claude", "Claude is planning the first step"] : ["agy", "Handing over to Antigravity"];
    case "probe_result": return p.is_error ? ["agy", "Trying Antigravity again"] : ["claude", "Claude is checking the work"];
    case "evidence": case "gate": case "verify": return ["claude", p.passed === false && p.feedback ? "Sending the problem back" : "Claude is checking the work"];
    case "check": return p.passed ? ["claude", "Claude is moving to the next part"] : ["agy", "Sending the feedback back"];
    case "retry": return ["claude", "Claude didn't answer, trying again shortly"];
    case "compose": return ["claude", "Finishing up"];
    case "repair": return ["agy", "Repairing what the final checks found"];
    default: return ["claude", "Claude is planning"];
  }
}

/** Cut the log into blocks: the opening plan, one block per step, the result, the lessons. */
function blocksOf({ task, nodes, events }) {
  const root = nodes.find((n) => !n.parent_id), byId = new Map(nodes.map((n) => [n.id, n])), blocks = [], steps = new Map();
  const end = events.findLastIndex((e) => e.phase === "task_end");
  const last = events[events.length - 1];
  const loose = (e) => {
    const prev = blocks[blocks.length - 1];
    if (prev?.type === "rows") prev.events.push(e); else blocks.push({ key: "r" + e.id, type: "rows", events: [e] });
  };
  blocks.push({ key: "ask", type: "ask", goal: task.goal });
  for (const e of end < 0 ? events : events.slice(0, end)) {
    const n = byId.get(e.node_id);
    if (!n || (n === root && n.kind === "split") || (n === root && (e.phase === "recall" || e.phase === "propose"))) {
      if (n === root && e.phase === "propose") blocks.push({ key: "p" + e.id, type: "say", text: e.payload.approach });
      if (describe(e) && !(task.status === "paused" && e === last)) loose(e);  // the pause gets its own box
      continue;
    }
    if (!steps.has(n.id)) { const b = { key: "n" + n.id, type: "step", node: n, single: n === root, events: [], halted: task.status !== "running" }; steps.set(n.id, b); blocks.push(b); }
    steps.get(n.id).events.push(e);
  }
  if (task.status === "running" && last) blocks.push({ key: "live", type: "live", id: last.id, last });
  if (task.status === "running" && !last) blocks.push({ key: "live", type: "live", id: 0, last: { phase: "", payload: {}, ts: task.created_at } });
  if (task.status === "paused") blocks.push({ key: "paused", type: "paused", why: events.findLast((e) => e.phase === "paused")?.payload.error || "" });
  if (task.status === "succeeded" || task.status === "failed")
    blocks.push({ key: "result", type: "result", ok: task.status === "succeeded", text: task.result, cwd: task.cwd, took: task.finished_at - task.created_at });
  if (end >= 0) {
    const after = events.slice(end + 1).filter(describe);
    if (after.length) blocks.push({ key: "learned", type: "rows", events: after });
    if (learning()) blocks.push({ key: "learning", type: "learning" });
  }
  return blocks;
}

const DRAW = {
  ask(b) {
    const box = el("div", "ask", b.goal);
    if (b.goal.length < 700 && b.goal.split("\n").length < 12) return [box];
    box.classList.add("long");
    const more = el("button", "link more", "Show all");
    more.onclick = () => { more.textContent = box.classList.toggle("long") ? "Show all" : "Show less"; };
    return [box, more];
  },
  say: (b) => [markdown(b.text)],
  rows: (b) => [el("div", "rows loose", ...b.events.map((e) => eventRow(e, true)))],
  step(b) {
    const n = b.node, runs = b.events.filter((e) => e.phase === "probe_result").length;
    const status = n.status === "running" && b.halted ? "paused" : n.status;
    const aside = el("span", "aside", runs > 1 ? `${runs} runs` : "");
    const box = el("details", "step", el("summary", "", statusIcon(status), el("span", "name", b.single ? "Doing it in one step" : n.goal), aside, icon("chevron", "chev")));
    box.dataset.key = b.key;
    box.style.marginLeft = Math.max(0, n.depth - 1) * 20 + "px";
    // finished steps fold away; what is running or went wrong stays in view
    remember(box, b.key, status !== "succeeded", () => box.append(el("div", "rows", ...b.events.map((e) => eventRow(e)).filter(Boolean))));
    return [box];
  },
  live(b) {
    const [who, text] = activity(b.last);
    const line = el("div", "live", pair(who), el("span", "", text), ticking(b.last.ts));
    line.setAttribute("role", "status");
    const quiet = el("p", "stale", "Nothing new for over half an hour. If the window running this task was closed, take it over with ", el("code", "", `harness resume ${cur.id} --force`), ".");
    return now() - b.last.ts > 2100 ? [line, quiet] : [line];
  },
  learning() { return [el("div", "live", pair("claude"), el("span", "", "Claude is noting what the team learned"))]; },
  paused(b) {
    const go = el("button", "btn", "Resume"), err = el("span", "err");
    go.onclick = async () => {
      go.disabled = true; err.textContent = "";
      try { await api(`/api/tasks/${cur.id}/resume`, {}); refresh(); } catch (e) { err.textContent = problem(e); go.disabled = false; }
    };
    return [el("div", "callout", el("h3", "", icon("pause", "st paused"), "Paused"), el("p", "", b.why), el("p", "", "Finished steps are kept."), el("div", "acts", go, err))];
  },
  result(b) {
    const out = [];
    if (!b.ok) out.push(el("p", "verdict", icon("x", "st bad"), "The goal was not met"));
    out.push(markdown(b.text || (b.ok ? "Done." : "No result was recorded.")));
    const copy = el("button", "link", icon("copy"), el("b", "", "Copy"));
    copy.lastChild.style.fontWeight = "inherit";
    copy.onclick = async () => {
      let ok = true;
      try { await navigator.clipboard.writeText(b.text || ""); } catch { ok = false; }
      copy.lastChild.textContent = ok ? "Copied" : "Couldn't copy";
      setTimeout(() => { copy.lastChild.textContent = "Copy"; }, 1600);
    };
    const after = el("div", "after", copy);
    if (b.cwd) {
      const again = el("button", "link", icon("folder"), "New task in this folder");
      again.onclick = () => { $("#cwd").value = b.cwd; $("#verify").value = cur.task.options.verify || ""; fields(); location.hash = "new"; };
      after.append(again);
    }
    after.append(el("span", "", `Took ${dur(b.took)}`));
    return [...out, after];
  },
};

// Blocks that grow while you may be reading them: add the new rows, leave the old ones in place.
const GROW = {
  rows(old, b) {
    old.nodes[0].append(...b.events.slice(old.block.events.length).map((e) => eventRow(e, true)));
  },
  step(old, b) {
    const box = old.nodes[0], fresh = DRAW.step(b)[0], rows = box.querySelector(".rows");
    box.querySelector("summary > .st").replaceWith(fresh.querySelector("summary > .st"));
    box.querySelector("summary > .aside").replaceWith(fresh.querySelector("summary > .aside"));
    if (rows) rows.append(...b.events.slice(old.block.events.length).map((e) => eventRow(e)).filter(Boolean));
    else if (fresh.querySelector(".rows")) box.append(fresh.querySelector(".rows"));
    box.open = fresh.open;
  },
};

function drawTask() {
  const c = cur, box = $("#task"), scroller = $("#scroller");
  const atEnd = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  let grew = false, before = null;
  const keep = new Set();
  for (const b of blocksOf(c)) {
    keep.add(b.key);
    const sig = JSON.stringify([b, b.type === "live" && now() - b.last.ts > 2100]);
    const old = c.blocks.get(b.key);
    let nodes = old?.nodes;
    if (old && old.sig !== sig && GROW[b.type]) {
      GROW[b.type](old, b);
      old.sig = sig; old.block = b;
      grew = true;
    } else if (old?.sig !== sig) {
      nodes = DRAW[b.type](b);
      if (old) old.nodes[0].before(...nodes); else if (before) before.after(...nodes); else box.prepend(...nodes);
      old?.nodes.forEach((x) => x.remove());
      c.blocks.set(b.key, { sig, nodes, block: b });
      grew = true;
    } else if (before && before.nextSibling !== nodes[0]) before.after(...nodes);
    before = nodes[nodes.length - 1];
  }
  for (const [k, v] of c.blocks) if (!keep.has(k)) { v.nodes.forEach((x) => x.remove()); c.blocks.delete(k); }
  // follow a running task, unless the person scrolled up to read
  if (grew && (c.fresh ? c.task.status === "running" : atEnd)) scroller.scrollTop = scroller.scrollHeight;
  c.fresh = false;
  heading();
  drawPanel(c);
}

function drawPanel({ task, nodes, events }) {
  const files = new Map();
  for (const e of events) if (e.phase === "evidence") for (const how of ["added", "modified", "deleted"])
    for (const f of e.payload[how]) files.set(f, how === "modified" && files.get(f) === "added" ? "added" : how);
  if (!changed("panel", [task, nodes, [...files], events.filter((e) => e.phase === "propose" || e.phase === "replan").length])) return;
  const panel = $("#panel"), top = panel.scrollTop, open = task.status === "running" || task.status === "paused";
  panel.replaceChildren(el("h2", "", "Plan"));

  const root = nodes.find((n) => !n.parent_id);
  const draw = (parent) => {
    const kids = nodes.filter((n) => n.parent_id === parent.id);
    for (const n of kids) {
      const status = n.status === "running" && !(task.status === "running") ? "paused" : n.status;
      const b = el("button", "todo-item", statusIcon(status), el("span", "", n.goal));
      b.style.paddingLeft = 8 + (n.depth - 1) * 16 + "px";
      b.title = STATUS_WORD[status] + ": " + n.goal;
      b.onclick = () => jump("n" + n.id);
      panel.append(b);
      draw(n);
    }
    // steps in the current plan that haven't started
    const plan = events.findLast((e) => e.node_id === parent.id && (e.phase === "propose" || e.phase === "replan") && e.payload.subgoals.length);
    if (!open || !plan || parent.status !== "running") return;
    for (const g of plan.payload.subgoals.slice(kids.filter((n) => n.kind !== "repair" && n.created_at >= plan.ts).length)) {
      const w = el("div", "todo-item waiting", statusIcon("todo"), el("span", "", g));
      w.style.paddingLeft = 8 + parent.depth * 16 + "px";
      panel.append(w);
    }
  };
  if (!root || (!root.kind && open)) panel.append(el("p", "quiet", "Claude is still planning."));
  else if (root.kind === "split") draw(root);
  else {
    const b = el("button", "todo-item", statusIcon(root.status === "running" && task.status !== "running" ? "paused" : root.status), el("span", "", "Doing it in one step"));
    b.onclick = () => jump("n" + root.id);
    panel.append(b); draw(root);
  }

  if (task.cwd) {
    panel.append(el("h2", "", "Files changed"));
    if (!files.size) panel.append(el("p", "quiet", "None so far."));
    const ul = el("ul", "files"), all = [...files].sort();
    for (const [f, how] of all.slice(0, 40)) { const name = el("span", "", f); name.title = f; ul.append(el("li", "", name, el("span", "how", how === "added" ? "new" : how === "deleted" ? "deleted" : "edited"))); }
    panel.append(ul);
    if (all.length > 40) panel.append(el("p", "quiet", `and ${all.length - 40} more`));
  }

  panel.append(el("h2", "", "Details"));
  const dl = el("dl"), add = (k, v) => dl.append(el("dt", "", k), el("dd", "", v));
  add("Status", STATUS_WORD[task.status]);
  add("Started", when(task.created_at));
  add("Time", task.finished_at ? dur(task.finished_at - task.created_at) : ticking(task.created_at));
  if (task.cwd) add("Folder", task.cwd);
  if (task.options.verify) add("Verify", el("code", "", task.options.verify));
  if (task.options.mock) add("Executor", "Mock");
  add("Task id", el("code", "", task.id));
  panel.append(dl);
  panel.scrollTop = top;
}
function jump(key) {
  const step = document.querySelector(`.step[data-key="${key}"]`);
  if (!step) return;
  if (!step.open) step.querySelector("summary").click();
  step.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  step.classList.remove("flash"); void step.offsetWidth; step.classList.add("flash");
  if (tight()) { panelOpen = false; overview(); }
}

// ---- lessons ------------------------------------------------------------------------
const HIST = { add: "Added", reinforce: "Reinforced", revise: "Revised", retire: "Retired", restore: "Restored", used: "Used" };
function item(kind, x, text, whenText, facts, key) {
  const active = x.status === "active", verb = active ? "retire" : "restore";
  const btn = el("button", "act", active ? "Retire" : "Restore"), err = el("p", "err");
  btn.onclick = async () => {
    btn.disabled = true;
    try { await api(`/api/${kind}/${x.id}/${verb}`, {}); refresh(); } catch (e) { err.textContent = problem(e); btn.disabled = false; }
  };
  const hist = el("ul", "hist");
  for (const h of x.history) {
    const li = el("li", "", el("time", "", when(h.ts)), (HIST[h.action] || h.action) + (h.detail ? ": " + h.detail : ""));
    if (h.task_id) { const a = el("a", "", "open task"); a.href = "#task=" + h.task_id; li.append(" ", a); }
    hist.append(li);
  }
  const d = el("details", "", el("summary", "", "History", icon("chevron", "chev")), hist);
  remember(d, key, false);
  return el("div", "item", el("div", "", el("p", "text", text), el("p", "when", ...[].concat(whenText)), el("p", "facts", facts), d, err), btn);
}
function split(box, list, make, noun) {
  const active = list.filter((x) => x.status === "active"), rest = list.filter((x) => x.status !== "active");
  if (active.length) box.append(el("div", "list", ...active.map(make)));
  if (rest.length) {
    const d = el("details", "retired", el("summary", "", `${rest.length} retired`, icon("chevron", "chev")), el("div", "list", ...rest.map(make)));
    remember(d, noun + "-retired", !active.length);
    box.append(d);
  }
}
function drawLessons(lessons, checks) {
  const box = $("#lessons");
  box.replaceChildren(el("h2", "", "Lessons"),
    el("p", "", "After each task Claude looks back at what happened and keeps what is worth remembering. Lessons that fit are used when planning the next task."));
  if (!lessons.length) box.append(el("div", "blank", "No lessons yet. The first ones appear after a task finishes."));
  split(box, lessons, (l) => {
    const facts = [l.uses ? `Used in ${plural(l.uses, "task")}, ${l.wins} succeeded` : "Not used yet"];
    if (l.reinforced) facts.push(`confirmed ${plural(l.reinforced, "time")}`);
    for (const c of l.checks.filter((x) => x.status === "active")) facts.push(`enforced by a check that caught ${plural(c.catches, "problem")}`);
    return item("lessons", l, l.text, "When: " + l.applies_when, facts.join(", "), "l" + l.id);
  }, "lessons");

  box.append(el("h3", "sub", "Automatic checks"),
    el("p", "lead", "Lessons turned into rules the harness checks by itself after every Antigravity run. Claude creates one when a written lesson wasn't enough to stop a mistake."));
  if (!checks.length) box.append(el("div", "blank", "No checks yet. You can add one with ", el("code", "", "harness checks add"), "."));
  split(box, checks, (c) => {
    const sp = c.spec;
    const what = c.kind === "forbid" ? ["Forbids ", el("code", "", sp.pattern), " in ", el("code", "", sp.glob.join(", "))]
      : ["Requires ", el("code", "", sp.path), sp.contains.length ? " mentioning " + sp.contains.join(", ") : "", ...(sp.pattern ? [" matching ", el("code", "", sp.pattern)] : [])];
    if (c.applies_when) what.push(", when: " + c.applies_when);
    if (c.scope !== "global") what.push(", only in " + c.scope.replace(/^project:/, ""));
    const learned = c.history.some((h) => h.action === "add" && h.task_id);
    return item("checks", c, c.message, what, `Ran ${plural(c.runs, "time")}, caught ${plural(c.catches, "problem")}, ${learned ? "created by Claude" : "added by hand"}`, "c" + c.id);
  }, "checks");
}

// ---- scorecard ----------------------------------------------------------------------
function barChart(title, values, { max, fmt, color }) {
  const W = 360, H = 170, L = 38, B = 22, T = 10, slot = (W - L) / values.length, bw = Math.max(2, Math.min(34, slot * .6));
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${title}: ${values.map(fmt).join(", ")}` });
  for (const f of [0, .5, 1]) {
    const y = T + (H - T - B) * (1 - f);
    s.append(svg("line", { x1: L, x2: W, y1: y, y2: y, stroke: "var(--line)" }), svg("text", { x: L - 8, y: y + 4, "text-anchor": "end" }, fmt(max * f)));
  }
  const every = Math.ceil(values.length / 15);
  values.forEach((v, i) => {
    const mid = L + slot * (i + .5), h = (H - T - B) * (v / max);
    s.append(svg("rect", { x: mid - bw / 2, y: H - B - h, width: bw, height: h, rx: Math.min(3, bw / 2), fill: color }, svg("title", {}, `Round ${i + 1}: ${fmt(v)}`)));
    if (i % every === 0) s.append(svg("text", { x: mid, y: H - 6, "text-anchor": "middle" }, String(i + 1)));
  });
  return el("div", "", el("h3", "", title), s);
}

let roundMock = null;
function drawScorecard(card) {
  const box = $("#score"), wide = box.querySelector(".wide")?.scrollLeft;
  box.replaceChildren(el("h2", "", "Scorecard"),
    el("p", "", "A practice round gives the team the same tasks in fresh folders and grades them on the outcome. Run one now and then to see whether the lessons help."));

  const btn = el("button", "btn", card.running ? "Round running" : "Run practice round"), err = el("span", "err");
  btn.disabled = card.running;
  const mock = el("input"); mock.type = "checkbox";
  mock.disabled = !config.agy_configured;
  mock.checked = roundMock ?? !config.agy_configured;
  mock.onchange = () => { roundMock = mock.checked; };
  btn.onclick = async () => {
    btn.disabled = true; err.textContent = "";
    try { await api("/api/practice", { mock: mock.checked }); refresh(); } catch (e) { err.textContent = problem(e); btn.disabled = false; }
  };
  const bar = el("div", "runbar", btn);
  if (card.running) {
    const r = card.rounds.findLast((x) => x.status === "running");
    bar.append(pair("claude"), el("span", "hint", `${r.n} of ${card.suite.length} tasks graded`));
  } else bar.append(el("label", "pill toggle", mock, "Mock executor"), el("span", "hint", plural(card.suite.length, "task") + " per round"));
  box.append(bar, err);

  const rounds = card.rounds.filter((r) => r.n);
  if (!rounds.length) { box.append(el("div", "blank", card.running ? "Results appear here as each task is graded." : "No practice rounds yet.")); return; }

  // an unfinished round would drag the comparison down
  const done = rounds.filter((r) => r.status === "finished"), last = done[done.length - 1], prev = done[done.length - 2];
  if (last) {
    const stat = (v, k, d, upIsGood, unit = "", digits = 0) => {
      const b = el("div", "stat", el("b", "", v), el("span", "", k));
      if (d != null && Math.abs(d) >= .05) b.append(el("span", (d > 0) === upIsGood ? "better" : "worse", `${d > 0 ? "up" : "down"} ${Math.abs(d).toFixed(digits)}${unit}`));
      return b;
    };
    box.append(el("div", "stats",
      stat(Math.round(last.pass_rate * 100) + "%", "passed in the latest round", prev && (last.pass_rate - prev.pass_rate) * 100, true, " points"),
      stat(last.avg_runs.toFixed(1), "Antigravity runs per task", prev && last.avg_runs - prev.avg_runs, false, "", 1),
      stat(last.overconfident, "wrongly thought they had passed", prev && last.overconfident - prev.overconfident, false),
      stat(last.lessons_active, "lessons known at the start")));
    box.append(el("div", "charts",
      barChart("Pass rate by round", done.map((r) => r.pass_rate), { max: 1, fmt: (v) => Math.round(v * 100) + "%", color: "var(--ok)" }),
      barChart("Antigravity runs per task", done.map((r) => r.avg_runs), { max: Math.max(1, ...done.map((r) => r.avg_runs)), fmt: (v) => v.toFixed(1), color: "var(--agy)" })));
  }

  const head = el("tr", "", el("th", "", "Task"));
  rounds.forEach((r, i) => { const th = el("th", "", `Round ${i + 1}`); th.title = (r.label ? r.label + ", " : "") + new Date(r.started_at * 1000).toLocaleString(); head.append(th); });
  const t = el("table", "matrix", head), titles = Object.fromEntries(card.suite.map((x) => [x.id, x.title]));
  for (const pid of card.practice_ids) {
    const tr = el("tr", "", el("td", "", titles[pid] || pid));
    for (const r of rounds) {
      const x = r.results.find((y) => y.practice_id === pid), td = el("td");
      if (x) {
        const a = el(x.task_id ? "a" : "span", "", statusIcon(x.passed ? "succeeded" : "failed"), x.runs);
        if (x.task_id) a.href = "#task=" + x.task_id;
        a.title = x.notes || "";
        a.setAttribute("aria-label", `${x.passed ? "Passed" : "Failed"}, ${plural(x.runs, "run")}`);
        td.append(a);
      }
      tr.append(td);
    }
    t.append(tr);
  }
  const scroll = el("div", "wide", t);
  box.append(el("h3", "grid-h", "Results by task"), scroll, el("p", "fine", "The number is how many Antigravity runs it took. Click a result to open that task."));
  scroll.scrollLeft = wide ?? scroll.scrollWidth;  // newest round in view
}

// ---- new task -----------------------------------------------------------------------
const goal = $("#goal");
function grow() { goal.style.height = "auto"; goal.style.height = goal.scrollHeight + "px"; }
function ready() { $("#go").disabled = !goal.value.trim(); }
goal.oninput = () => { grow(); ready(); };
goal.onkeydown = (e) => {
  // isComposing: Enter that picks a Chinese candidate must not send the task
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); if (goal.value.trim()) $("#newtask").requestSubmit(); }
};
const base = (p) => p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p;
function fields() {
  for (const [id, name] of [["cwd", "Folder"], ["verify", "Verify"]]) {
    const v = $("#" + id).value.trim(), b = $("#b-" + id);
    b.classList.toggle("set", !!v);
    b.querySelector("span").textContent = v ? (id === "cwd" ? base(v) : v) : name;
  }
}
function openField(id, open) {
  $("#f-" + id).hidden = !open;
  $("#b-" + id).setAttribute("aria-expanded", open);
  if (open) $("#" + id).focus();
}
for (const id of ["cwd", "verify"]) {
  $("#b-" + id).onclick = () => openField(id, $("#f-" + id).hidden);
  $("#" + id).oninput = fields;
  $("#" + id).onkeydown = (e) => { if ((e.key === "Enter" && !e.isComposing) || e.key === "Escape") { e.preventDefault(); openField(id, false); goal.focus(); } };
}
$("#newtask").onsubmit = async (ev) => {
  ev.preventDefault();
  const err = $("#formerr"), cwd = $("#cwd").value.trim(), verify = $("#verify").value.trim();
  if ($("#go").disabled) return;
  if (verify && !cwd) { err.textContent = "The verify command needs a folder to run in. Choose one first."; openField("cwd", true); return; }
  $("#go").disabled = true; err.textContent = "";
  try {
    const { task_id } = await api("/api/tasks", { goal: goal.value.trim(), cwd: cwd || null, verify, mock: $("#mock").checked });
    goal.value = ""; grow();
    openField("cwd", false); openField("verify", false);
    location.hash = "task=" + task_id;
  } catch (e) {
    err.textContent = problem(e);
    if (/directory does not exist/i.test(err.textContent)) openField("cwd", true);
  }
  ready();
};

// ---- start --------------------------------------------------------------------------
if (narrow() || store.get("sidebar") === "0") $("#app").classList.add("side-off");
addEventListener("hashchange", route);
route();
