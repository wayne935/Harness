"use strict";
// The dashboard: plain JS, no build step. The address decides what is shown:
//   #new   #task=<id>   #lessons   #scorecard   #settings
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

// ---- language ------------------------------------------------------------------
// The English text is the key; zh.js holds the Traditional Chinese for each one.
let lang = "en";
const fill = (s, vars) => s.replace(/\{(\w+)\}/g, (m, k) => vars[k] ?? m);
const T = (en, vars = {}) => fill((lang === "zh" && ZH[en]) || en, vars);
const N = (n, one, many, vars = {}) => T(n === 1 && lang === "en" ? one : many, { n, ...vars });
const locale = () => (lang === "zh" ? "zh-TW" : "en");
const comma = (xs) => xs.join(lang === "zh" ? "，" : ", ");
/** Messages the harness itself writes (errors, why a task paused). */
function fromServer(text) {
  if (lang === "zh") for (const [re, zh] of ZH_SERVER) {
    const m = String(text).match(re);
    if (m) return String(text).replace(m[0], () => fill(zh, m));
  }
  return text;
}

// ---- small helpers -----------------------------------------------------------
const now = () => Date.now() / 1000;
const oneLine = (s, n = 200) => { s = String(s ?? "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; };
const bullets = (xs) => xs.map((x) => "• " + x).join("\n");
const numbered = (xs) => xs.map((x, i) => `${i + 1}. ${x}`).join("\n");
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", hour12: false });
const day = (ts) => new Date(ts * 1000).toLocaleDateString(locale(), { month: "short", day: "numeric" });
const isToday = (ts) => new Date(ts * 1000).toDateString() === new Date().toDateString();
const when = (ts) => (isToday(ts) ? clock(ts) : `${day(ts)}, ${clock(ts)}`);
function dur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return T("{s}s", { s });
  if (s < 3600) return T("{m}m {s}s", { m: Math.floor(s / 60), s: s % 60 });
  return T("{h}h {m}m", { h: Math.floor(s / 3600), m: Math.floor((s % 3600) / 60) });
}
const store = {  // localStorage can be blocked; preferences are not worth an error
  get(k) { try { return localStorage.getItem("harness." + k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem("harness." + k, v); } catch { /* ignore */ } },
};

class ApiError extends Error {}  // the harness answered with an error
class Offline extends Error {}   // the harness didn't answer
async function api(path, body) {
  const r = await fetch(path, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .catch((e) => { throw new Offline(e.message); });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = data.detail;
    throw new ApiError(Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || r.statusText);
  }
  return data;
}
const problem = (e) => (e instanceof ApiError ? fromServer(e.message) : T("Can't reach the harness. Is 'harness serve' still running?"));

const STATUS_WORD = { succeeded: "Succeeded", failed: "Failed", running: "Running", paused: "Paused", waiting: "Needs your answer" };
function statusIcon(s) {
  if (s === "succeeded") return icon("check", "st ok");
  if (s === "failed") return icon("x", "st bad");
  if (s === "paused") return icon("pause", "st paused");
  if (s === "waiting") return icon("ask", "st paused");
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
  if (m) return T("Practice: {id}", { id: m[1] });
  const h = goal.trim().match(/^#{1,6}\s+(.+)/);  // a pasted document: its heading is the title
  return oneLine(h ? h[1].replace(/[*`]/g, "") : goal, 120);
}
/** A step's short name: its 【title】, or else its first line. The whole text is shown inside the step. */
function stepTitle(goal) {
  const fix = goal.match(/^Repair round (\d+): /);
  if (fix) return T("Repair round {n}", { n: fix[1] });
  const m = goal.match(/^\s*【([^】]{1,80})】/);
  return m ? m[1] : oneLine(goal.trim().split("\n")[0], 90);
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

/** Who does the hands-on work in the open task: Antigravity, Claude on its own, or nobody in a test run. */
function worker() {
  const o = cur?.task?.options || {};
  if (o.mock) return { id: "agy", who: T("the stand-in") };
  return o.who === "claude" ? { id: "claude", who: "Claude" } : { id: "agy", who: "Antigravity" };
}
/** Which way the task went, and how far going direct got: did Claude take over, or look at the result? */
function wayOf(c) {
  const route = c.task.options.route || {}, find = (phase) => c.events.findLast((e) => e.phase === phase)?.payload;
  const direct = route.way === "direct", took = direct && find("takeover"), review = direct && !took && find("review");
  return { why: route.why, direct, took, review, solo: direct && !took && !review?.needed && !find("repair") };
}
/** Did one of them do the whole task, with nobody planning or checking? */
const alone = (o) => !o.mock && (o.who === "claude" || o.who === "antigravity");

function checkSpec(c) { return c ? `\n  check: ${c.kind} ${c.kind === "forbid" ? `/${c.pattern}/ in ${c.glob.join(", ")}` : c.path} (${c.message})` : ""; }

/** One event as {label, text, detail, bad}; null for events shown some other way. */
function describe(e) {
  const p = e.payload, { who } = worker();
  switch (e.phase) {
    case "task_start": case "task_end": return null;
    case "restore_point": return p.ok ? null : { label: T("No restore point"), text: T("The folder couldn't be saved before the work began, so this task can't be undone.") + "\n" + p.why };
    case "undo": case "redo": return { label: e.phase === "undo" ? T("Changes undone") : T("Changes brought back"), snip: N(p.files, "{n} file", "{n} files"), detail: undoList(p) };
    case "answers": return { label: p.assumed ? T("Went with the suggested answers") : T("You answered"),
      snip: comma(p.answers.map((a) => a.answer)), text: p.answers.map((a) => `${a.question}\n${a.answer}`).join("\n\n") };
    case "resume": return { label: T("Resumed") };
    case "propose": return e.actor === "harness" && !p.approach ? null : {
      label: p.kind === "split" ? N(p.subgoals.length, "Planned {n} step", "Planned {n} steps") : T("Planned the work"), text: p.approach,
      detail: (p.kind === "split" ? T("Steps:") + "\n" + numbered(p.subgoals) : T("Instructions for {who}:", { who }) + "\n" + p.instructions)
        + "\n\n" + T("Done when:") + "\n" + bullets(p.success_criteria) };
    case "probe_send": return p.follow_up
      ? { label: T("Sent back to {who}", { who }), text: p.follow_up }
      : { label: p.attempt > 1 ? T("Sent to {who} again", { who }) : T("Sent to {who}", { who }), detail: p.prompt, snip: p.prompt };
    case "probe_result": return { label: p.is_error ? T("{who} hit an error", { who }) : T("{who} replied", { who }), detail: p.output, snip: p.output, bad: p.is_error };
    case "evidence": {
      const all = [...p.added, ...p.modified, ...p.deleted];
      return { label: all.length ? N(all.length, "{n} file changed", "{n} files changed") : T("No files changed"), snip: all.join(", "), diff: all.length ? p.text : null };
    }
    case "precheck": return { label: p.passed ? T("Before the work, the verify command already passed") : T("Before the work, the verify command didn't pass yet"),
      snip: p.command, detail: `$ ${p.command}\n${p.output}${p.exit == null ? "" : `\n[exit ${p.exit}]`}` };
    case "review": return p.needed ? { label: T("Asked Claude to check"), text: reviewWhy(p) } : { label: T("Accepted without Claude"), text: reviewWhy(p) };
    case "takeover": return { label: T("Claude took over"), bad: true, text: tookWhy(p), detail: p.problem };
    case "briefing": {
      const cut = p.files.filter((f) => f.cut);
      return cut.length ? { label: T("Claude saw only part of a file"), bad: true, snip: cut.map((f) => f.path).join(", "), text: cutText(cut) }
        : { label: T("Claude read the project's rules and goals"), snip: p.files.map((f) => f.path).join(", ") };
    }
    case "tryout_send": return { label: T("Having the result tried out"), snip: T("in a new conversation that didn't do the work"), detail: p.prompt };
    case "tryout_result": return null;
    case "tryout_error": return { label: T("Trying out the result hit an error"), bad: true, text: p.error };
    case "tryout": return p.outcome === "skipped" ? { label: T("Not tried out"), text: p.why === "documents" ? T("Only documents changed, so there is nothing to open and use.") : T("No file changed, so there is nothing to open and use.") }
      : { label: T(TRIED[p.outcome]), bad: p.outcome !== "works", snip: p.outcome === "not_tried" ? p.why : p.summary || p.steps.map((s) => s.did).join(" "), tryout: p };
    case "show_files": return { label: T("Claude read whole files before judging"), snip: p.files.join(", ") };
    case "gate": {
      const fails = p.results.filter((r) => !r.passed);
      return { label: p.passed ? T("Automatic checks passed") : T("Automatic checks found a problem"), bad: !p.passed,
        text: p.passed ? comma([N(p.results.length, "{n} check", "{n} checks"), N(p.changed.length, "{n} changed file", "{n} changed files")]) : fails.map((r) => r.message).join("\n"),
        detail: p.results.map((r) => `${r.passed ? "pass" : "FAIL"}  ${r.message}${r.hits.length ? "\n      " + r.hits.join("\n      ") : ""}`).join("\n")
          + (p.changed.length ? "\n\n" + T("Changed files:") + "\n" + p.changed.join("\n") : "") };
    }
    case "verify": return { label: p.passed ? T("Verify command passed") : p.exit == null ? T("Verify command timed out") : T("Verify command failed"),
      bad: !p.passed, snip: p.command, detail: `$ ${p.command}\n${p.output}${p.exit == null ? "" : `\n[exit ${p.exit}]`}` };
    case "sources": return { label: T("Checked the cited sources"), snip: tally(p.claims), claims: p.claims, bad: p.claims.some((c) => c.verdict === "unsupported") };
    case "check": return e.actor === "harness" ? null : p.passed ? { label: T("Accepted"), text: p.summary }
      : { label: T("Not there yet"), bad: true, text: p.feedback || p.summary, detail: p.feedback && p.summary ? T("So far:") + "\n" + p.summary : null };
    case "compose": return { label: p.passed ? T("Put the results together") : T("Put the results together, with gaps"), bad: !p.passed,
      text: p.passed ? p.result : p.gaps || p.result, detail: p.passed || !p.gaps ? null : p.result };
    case "replan": return { label: { continue: T("Carried on after a problem"), replace: T("Changed the plan"), stop: T("Gave up on this part") }[p.action], bad: p.action === "stop",
      text: p.reason, detail: (p.subgoals.length ? T("New steps:") + "\n" + numbered(p.subgoals) + "\n\n" : "") + T("Because:") + "\n" + p.problem };
    case "repair": return { label: T("Final checks found problems, repairing"), bad: true, detail: p.problem, snip: p.problem.replace(/^Somebody opened the result[^\n]*\n/, "") };
    case "retry": return { label: T("Claude didn't answer, trying again"), bad: true, text: p.error };
    case "paused": return { label: T("Paused"), bad: true, text: fromServer(p.error) };
    case "error": return { label: T("Error"), bad: true, text: p.error };
    case "recall": return { label: N(p.lessons.length, "Recalled {n} lesson", "Recalled {n} lessons"), text: bullets(p.lessons.map((l) => l.text)), snip: p.lessons.map((l) => l.text).join(" ") };
    case "grade": return { label: p.passed ? T("Graded: pass") : T("Graded: fail"), bad: !p.passed, detail: p.notes,
      text: p.passed === p.self_passed ? T("Agrees with the team's own check.") : p.passed ? T("The team thought it failed, but it passed.") : T("The team thought it passed, but it failed.") };
    case "reflect": return { label: T("Looked back on the task"), text: p.summary,
      detail: [p.went_well.length && T("Went well:") + "\n" + bullets(p.went_well), p.went_wrong.length && T("Went wrong:") + "\n" + bullets(p.went_wrong)].filter(Boolean).join("\n\n") };
    case "update": {
      const a = p.applied, parts = [];
      for (const [k, w] of [["add", "{n} added"], ["reinforce", "{n} reinforced"], ["revise", "{n} revised"], ["retire", "{n} retired"], ["promote", "{n} turned into a check"], ["demote", "{n} no longer a check"]])
        if ((a[k] || []).length) parts.push(T(w, { n: a[k].length }));
      const refused = (a.skipped || []).filter((x) => x.why);
      return { label: parts.length ? T("Updated the lessons") : T("No lessons changed"), snip: comma(parts),
        detail: [...p.ops.map((o) => `${o.action}${o.lesson_id ? " " + o.lesson_id : ""}: ${o.text || ""}${checkSpec(o.check)}${o.reason ? "\n  why: " + o.reason : ""}`),
          refused.length && T("Not applied:") + "\n" + bullets(refused.map((x) => `${x.action} ${x.lesson_id || ""}: ${x.why}`))].filter(Boolean).join("\n\n") };
    }
    case "auto_retire": return { label: T("Retired lessons that weren't helping"), text: p.lessons.join(", ") };
    default: return { label: e.phase, detail: JSON.stringify(p, null, 2) };
  }
}

const TRIED = { works: "Tried it out: works", problems: "Tried it out: problems found", not_tried: "Nobody could try it out" };
const cutText = (cut) => cut.map((f) => f.shown ? T("{path} has {size} characters and Claude sees {shown} of them, the start and the end.", { path: f.path, size: f.size.toLocaleString(), shown: f.shown.toLocaleString() })
  : T("{path} is too big, so Claude sees none of it.", { path: f.path })).join("\n") + "\n" + T("Shorten it, or move what isn't a rule to another file.");
/** What the tester did, with the screenshots and output it left. */
function tryoutView(p) {
  const box = el("div", "tryout"), url = (name) => `/api/tasks/${cur.id}/evidence/${p.folder}/${name}`;
  if (p.outcome === "not_tried") box.append(el("p", "", p.why));
  if (p.summary) box.append(el("p", "", p.summary));
  const list = el("ol");
  for (const s of p.steps) {
    const proof = el("div", "proof");
    for (const name of s.evidence) {
      const f = p.files[name], a = el("a", f.kind);
      a.href = url(name); a.target = "_blank"; a.rel = "noreferrer"; a.title = f.name;
      if (f.kind === "image") { const img = el("img"); img.src = url(name); img.alt = s.saw || f.name; img.loading = "lazy"; a.append(img); }
      else a.append(icon("copy"), f.name);
      proof.append(a);
    }
    list.append(el("li", "", el("p", "", s.did), s.saw ? el("p", "why", s.saw) : null, s.evidence.length ? proof : null));
  }
  if (p.steps.length) box.append(list);
  const part = (title, xs) => { if (xs.length) box.append(el("div", "", el("b", "", title), el("ul", "", ...xs.map((x) => el("li", "", x))))); };
  part(T("Problems:"), p.problems.map((x) => x.what + (x.repeat ? "\n" + x.repeat : "")));
  part(T("Not verified:"), p.not_tried);
  part(T("Changed while trying it out, and couldn't be put back:"), p.altered.slice(0, 20));
  if (p.by === "tester") box.append(el("p", "why", T("The one who tried it out decided this. Claude didn't look at the evidence.")));
  return box;
}

/** Why the harness did, or didn't, ask Claude to look at work that passed the verify command. */
function reviewWhy(p) {
  switch (p.why) {
    case "tests_changed": return T("The verify command passed, but Antigravity changed files that decide its result ({files}). It can't mark its own work, so Claude checked.", { files: p.files.slice(0, 5).join(", ") + (p.files.length > 5 ? "…" : "") });
    case "passed_before": return T("The verify command passed before the work too, so it can't show that the goal is met. Claude checked.");
    case "nothing_changed": return T("The verify command passes now, but no file changed, so Claude checked.");
    case "big_folder": return T("The folder is too big to be sure the tests weren't changed, so Claude checked.");
    default: return T("The verify command failed before the work and passes now, and Antigravity didn't change the tests. No need to ask Claude.");
  }
}
function tookWhy(p) {
  return { verify: T("The verify command didn't pass, so Claude planned the rest."), timeout: T("Antigravity ran out of time, so Claude planned the rest."),
    checks: T("The automatic checks kept failing, so Claude planned the rest.") }[p.why] || "";
}
/** Why the task went the way it did, in a few sentences. */
function whyText(w) {
  const first = { verify: T("A small task with a verify command, so it went straight to Antigravity without a plan from Claude."),
    no_verify: T("Without a verify command the harness can't tell right from wrong by itself, so Claude plans and checks."),
    long: T("The description is long, so this is no small task. Claude plans and checks."),
    off: T("Going straight to Antigravity is off in Settings, so Claude plans and checks.") }[w.why];
  return [first, w.took && tookWhy(w.took), w.review && reviewWhy(w.review)].filter(Boolean).join(lang === "zh" ? "" : " ");
}
/** Who decided that the result is good. */
function judge({ options }, w) {
  if (options.mock) return "Claude";
  if (alone(options)) return options.verify ? T("The verify command") : T("Nobody");
  return w.solo ? T("The verify command, not Claude") : options.verify ? T("Claude and the verify command") : "Claude";
}
const WHAT = { propose: "planning {n}", check: "checking {n}", replan: "changing the plan {n}", compose: "putting together {n}", reflect: "lessons {n}", grade: "grading {n}", judge_use: "looking at the evidence {n}" };
const times = (n) => N(n, "{n} time", "{n} times");

/** What undo would do, or did, as lines of text. */
function undoList(p) {
  const part = (title, paths) => paths?.length ? title + "\n" + bullets(paths.slice(0, 40)) + (paths.length > 40 ? "\n" + T("and {n} more", { n: paths.length - 40 }) : "") : null;
  return [part(T("Put back:"), p.write), part(T("Deleted:"), p.delete), part(T("Kept, because they changed since:"), p.kept),
    part(T("Couldn't be put back, maybe open in another program:"), p.failed), part(T("Not covered, they are git repositories of their own:"), p.nested)].filter(Boolean).join("\n\n");
}

const VERDICTS = [["supported", "{n} supported"], ["unsupported", "{n} not supported"], ["unverified", "{n} not verified"]];
function tally(claims) { return comma(VERDICTS.map(([v, w]) => [claims.filter((c) => c.verdict === v).length, w]).filter(([n]) => n).map(([n, w]) => T(w, { n }))); }
/** What each cited page turned out to say about the statement it is cited for. */
function claimList(claims) {
  const list = el("ul", "claims");
  for (const [v] of VERDICTS) for (const c of claims.filter((x) => x.verdict === v)) {
    const link = el("a", "", c.url.replace(/^https?:\/\/(www\.)?/i, ""));
    if (/^https?:\/\//i.test(c.url)) { link.href = c.url; link.target = "_blank"; link.rel = "noopener noreferrer"; }
    const mark = v === "supported" ? icon("check", "st ok") : v === "unsupported" ? icon("x", "st bad") : icon("ask", "st paused");
    list.append(el("li", "", mark, el("div", "", c.claim ? el("p", "", c.claim) : null, c.quote && v === "supported" ? el("blockquote", "", c.quote) : null,
      v === "supported" ? null : el("p", "why", fromServer(c.reason)), link)));
  }
  return list;
}

function eventRow(e, said) {
  const d = describe(e);
  if (!d) return null;
  if (e.phase === "propose" && said === true) d.text = "";  // its text is already shown as prose above
  const who = e.actor === "executor" ? worker().id : WHO[e.actor] || "harness";
  const dot = el("span", "dot " + who);
  dot.title = T(WHO_NAME[who]);
  const t = el("time", "", clock(e.ts));
  t.title = new Date(e.ts * 1000).toLocaleString(locale());
  const head = [dot, el("span", "label", d.label), el("span", "snip", oneLine(d.snip ?? d.text)), t];
  if (!d.text && !d.detail && !d.diff && !d.claims && !d.tryout) return el("div", "row flat" + (d.bad ? " bad" : ""), ...head);
  const row = el("details", "row" + (d.bad ? " bad" : ""), el("summary", "", ...head, icon("chevron", "chev")));
  remember(row, "e" + e.id, false, () => {
    const body = el("div", "body");
    if (d.text) body.append(el("p", "", d.text));
    if (d.claims) body.append(claimList(d.claims));
    if (d.tryout) body.append(tryoutView(d.tryout));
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
let config = null, who = null, tasks = [], page = "home", cur = null, timer = null, scoreRunning = false, polling = 0;
const drawn = {};  // last data each area was drawn from
function changed(area, data) {
  const s = JSON.stringify(data);
  if (drawn[area] === s) return false;
  drawn[area] = s;
  return true;
}

function route() {
  const m = location.hash.match(/^#task=(\w+)/);
  const next = m ? "task" : location.hash === "#settings" ? "settings" : location.hash === "#lessons" ? "lessons" : location.hash === "#scorecard" ? "score" : "home";
  if (m && cur?.id !== m[1]) {
    cur = { id: m[1], task: null, nodes: [], events: [], lastId: 0, blocks: new Map(), fresh: true };
    $("#task").replaceChildren();
    $("#panel").replaceChildren();
    delete drawn.panel;
    opened.clear();
  }
  const moved = next !== page || !!m;
  page = next;
  for (const s of ["home", "task", "lessons", "score", "settings"]) $("#" + s).hidden = s !== page;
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
  const state = t && t.status !== "succeeded" ? T(STATUS_WORD[t.status]) + ": " : "";
  document.title = t ? state + titleOf(t.goal) : { lessons: T("Lessons"), score: T("Scorecard"), settings: T("Settings") }[page] || "Harness";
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
        c.task = d.task; c.nodes = d.nodes; c.usage = d.usage;
        c.events.push(...d.events);
        if (d.events.length) c.lastId = d.events[d.events.length - 1].id;
        drawTask();
      } catch (e) {
        if (!(e instanceof ApiError)) throw e;
        $("#task").replaceChildren(el("div", "blank", T("This task isn't in the log of the harness you are running. Pick another one from the sidebar.")));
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
    } else if (page === "settings") {
      const saved = await api("/api/settings");
      if (stale()) return;
      if (changed("settings", saved)) drawSettings(saved);
    }
    $("#offline").hidden = true;
  } catch (e) {
    if (stale()) return;
    console.error(e);
    $("#offline").hidden = !(e instanceof Offline);
  }
  const busy = (page === "task" && cur.task && (cur.task.status === "running" || learning())) || (page === "score" && scoreRunning);
  timer = setTimeout(refresh, busy ? 1200 : 4000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

async function loadConfig() {
  config = await api("/api/config");
  drawConfig();
}
function drawConfig() {
  const line = (who, name, val) => el("div", "", el("span", "who", el("span", "dot " + who), name), el("span", "val", val));
  $("#cfg").replaceChildren(line("claude", "Claude", T("{model}, {effort} effort", { model: modelName(config.model), effort: T(EFFORT[config.effort] || config.effort) })),
    line("agy", "Antigravity", config.agy_configured ? T("set up") : T("not connected")));
  $("#cfg").title = T("Log: {path}", { path: config.db_path }) + (config.learn ? "" : "\n" + T("Learning is off"));
  $("#model").textContent = modelName(config.model);
  $("#agy-note").hidden = config.agy_configured;
  if (who === null || !whoOptions()[who].ok || (who === "auto" && !config.direct_first)) who = usual();
  drawWho();
}

// ---- sidebar ------------------------------------------------------------------------
function drawTasks() {
  const sel = page === "task" ? cur?.id : null;
  if (!changed("tasks", [sel, new Date().toDateString(), tasks.map((t) => [t.id, t.status])])) return;
  const box = $("#tasks"), top = box.scrollTop, yesterday = new Date(Date.now() - 864e5).toDateString();
  box.replaceChildren();
  if (!tasks.length) box.append(el("p", "none", T("Tasks you start show up here.")));
  let group = null;
  for (const t of tasks) {
    const d = new Date(t.created_at * 1000).toDateString();
    const g = d === new Date().toDateString() ? T("Today") : d === yesterday ? T("Yesterday") : T("Earlier");
    if (g !== group) box.append(el("h2", "", (group = g)));
    const a = el("a", "recent", el("span", "", titleOf(t.goal)));
    a.href = "#task=" + t.id;
    a.title = `${oneLine(t.goal, 300)}\n${T(STATUS_WORD[t.status])}, ${when(t.created_at)}`;
    if (t.status !== "succeeded") {  // success is the quiet case
      const s = statusIcon(t.status);
      s.setAttribute("role", "img"); s.removeAttribute("aria-hidden"); s.setAttribute("aria-label", T(STATUS_WORD[t.status]));
      a.append(s);
    }
    mark(a, t.id === sel);
    box.append(a);
  }
  box.scrollTop = top;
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
  const w = last && wayOf(cur);
  if (w?.direct && !w.took && cur.task.status === "succeeded" && cur.events.filter((e) => e.phase === "probe_result").length === 1) return false;  // right the first time
  return !!last && !!config?.learn && !alone(cur.task.options) && ["task_end", "auto_retire", "reflect"].includes(last.phase) && now() - last.ts < 900;
}

/** Who has the work right now, and what they are doing. */
function activity(last) {
  const p = last.payload, { id, who } = worker(), way = wayOf(cur), solo = alone(cur.task.options) || way.solo;
  if (way.solo && !cur.events.some((e) => e.phase === "precheck")) return ["", T("Running the verify command once before the work")];
  switch (last.phase) {
    case "probe_send": return [id, p.follow_up ? T("{who} is fixing it", { who }) : T("{who} is working", { who })];
    case "propose": return p.kind === "split" ? ["claude", T("Claude is planning the first step")] : [id, T("Handing over to {who}", { who })];
    case "probe_result": return p.is_error ? [id, T("Trying {who} again", { who })] : solo ? [id, T("Checking the result")] : ["claude", T("Claude is checking the work")];
    case "evidence": case "show_files": case "gate": case "verify": case "sources":
      return [solo ? id : "claude", p.passed === false && p.feedback ? T("Sending the problem back") : solo ? T("Checking the result") : T("Claude is checking the work")];
    case "check": return solo ? [id, T("Finishing up")] : p.passed ? ["claude", T("Claude is moving to the next part")] : [id, T("Sending the feedback back")];
    case "review": return p.needed ? ["claude", T("Claude is checking the work")] : [id, T("Finishing up")];
    case "retry": return ["claude", T("Claude didn't answer, trying again shortly")];
    case "compose": return ["claude", T("Finishing up")];
    case "tryout_send": case "tryout_error": return [id, T("{who} is trying out the result", { who })];
    case "tryout_result": return solo ? [id, T("Finishing up")] : ["claude", T("Claude is looking at the evidence")];
    case "repair": return [id, T("Repairing what the final checks found")];
    default: return solo ? [id, T("Handing over to {who}", { who })] : ["claude", T("Claude is planning")];
  }
}

/** Cut the log into blocks: the opening plan, one block per step, the result, the lessons. */
function blocksOf(c) {
  const { task, nodes, events } = c, way = wayOf(c), took = events.findIndex((e) => e.phase === "takeover");
  const root = nodes.find((n) => !n.parent_id), byId = new Map(nodes.map((n) => [n.id, n])), blocks = [], steps = new Map();
  const end = events.findLastIndex((e) => e.phase === "task_end");
  const last = events[events.length - 1], pause = events.findLast((e) => e.phase === "paused");
  const loose = (e) => {
    const prev = blocks[blocks.length - 1];
    if (prev?.type === "rows") prev.events.push(e); else blocks.push({ key: "r" + e.id, type: "rows", events: [e] });
  };
  blocks.push({ key: "ask", type: "ask", goal: task.goal });
  for (const e of end < 0 ? events : events.slice(0, end)) {
    const n = byId.get(e.node_id);
    if (e.phase === "resume" && events[events.indexOf(e) - 1]?.phase === "answers") continue;  // answering is what started it
    // the direct attempt is a block of its own, also when Claude took over afterwards
    const first = way.direct && n === root && (took < 0 || events.indexOf(e) <= took);
    if (!n || (n === root && n.kind === "split" && !first) || (n === root && ["recall", "propose", "answers"].includes(e.phase))) {
      if (n === root && e.phase === "propose" && e.payload.approach) blocks.push({ key: "p" + e.id, type: "say", text: e.payload.approach });
      if (describe(e) && !(task.status === "paused" && e === pause)) loose(e);  // the pause gets its own box
      continue;
    }
    const key = (first ? "d" : "n") + n.id;
    if (!steps.has(key)) { const b = { key, type: "step", node: first && took >= 0 ? { ...n, status: "failed" } : n, single: n === root, direct: first, events: [], halted: task.status !== "running" }; steps.set(key, b); blocks.push(b); }
    steps.get(key).events.push(e);
  }
  if (task.status === "running" && last) blocks.push({ key: "live", type: "live", id: last.id, last });
  if (task.status === "running" && !last) blocks.push({ key: "live", type: "live", id: 0, last: { phase: "", payload: {}, ts: task.created_at } });
  if (task.status === "waiting") blocks.push({ key: "ask-user", type: "questions", questions: events.findLast((e) => e.phase === "propose").payload.questions });
  if (task.status === "paused") blocks.push({ key: "paused", type: "paused", why: events.findLast((e) => e.phase === "paused")?.payload.error || "", at: task.resume_at,
    over: task.resume_at ? null : events.findLast((e) => e.phase === "paused")?.payload.limit_over_at });
  // each step's last look at its sources is what the result rests on
  const claims = [...new Map(events.filter((e) => e.phase === "sources").map((e) => [e.node_id, e.payload.claims])).values()].flat();
  if (task.status === "succeeded" || task.status === "failed")
    blocks.push({ key: "result", type: "result", ok: task.status === "succeeded", text: task.result, cwd: task.cwd, took: task.finished_at - task.created_at, claims, tried: events.findLast((e) => e.phase === "tryout" && e.payload.outcome !== "skipped")?.payload,
      used: c.usage, solo: way.solo, unchecked: !!events.findLast((e) => e.phase === "check")?.payload.unchecked });
  if (end >= 0) {
    const after = events.slice(end + 1).filter(describe);
    if (after.length) blocks.push({ key: "learned", type: "rows", events: after });
    if (learning()) blocks.push({ key: "learning", type: "learning" });
  }
  if (["succeeded", "failed", "paused"].includes(task.status) && events.some((e) => e.phase === "restore_point" && e.payload.ok))
    blocks.push({ key: "undo", type: "undo", undone: events.findLast((e) => e.phase === "undo" || e.phase === "redo")?.phase === "undo" });
  return blocks;
}

function stopButton(path, hint, err) {
  const stop = el("button", "link", icon("stop"), T("Stop"));
  stop.title = hint;
  stop.onclick = async () => {
    stop.disabled = true; err.textContent = "";
    try { await api(path, {}); refresh(); } catch (e) { err.textContent = problem(e); stop.disabled = false; }
  };
  return stop;
}

/** The step's whole text, folded, as the first row inside it. */
function fullGoal(goal, key) {
  const box = el("details", "row", el("summary", "", el("span", "label", T("What this step should do")), el("span", "snip", oneLine(goal)), icon("chevron", "chev")));
  box.dataset.key = key + "-goal";
  remember(box, key + "-goal", false, () => box.append(el("div", "body", el("div", "prose", goal))));
  return box;
}

const DRAW = {
  ask(b) {
    const box = el("div", "ask", b.goal);
    if (b.goal.length < 700 && b.goal.split("\n").length < 12) return [box];
    box.classList.add("long");
    const more = el("button", "link more", T("Show all"));
    more.onclick = () => { more.textContent = box.classList.toggle("long") ? T("Show all") : T("Show less"); };
    return [box, more];
  },
  say: (b) => [markdown(b.text)],
  rows: (b) => [el("div", "rows loose", ...b.events.map((e) => eventRow(e, true)))],
  step(b) {
    const n = b.node, runs = b.events.filter((e) => e.phase === "probe_result").length;
    const status = n.status === "running" && b.halted ? "paused" : n.status;
    const aside = el("span", "aside", runs > 1 ? T("{n} runs", { n: runs }) : "");
    const box = el("details", "step", el("summary", "", statusIcon(status), el("span", "name", b.direct ? T("Straight to Antigravity") : b.single ? T("Doing it in one step") : stepTitle(n.goal)), aside, icon("chevron", "chev")));
    box.dataset.key = b.key;
    box.style.marginLeft = Math.max(0, n.depth - 1) * 20 + "px";
    // finished steps fold away; what is running or went wrong stays in view
    remember(box, b.key, status !== "succeeded", () => box.append(el("div", "rows",
      !b.single && stepTitle(n.goal) !== n.goal.trim() ? fullGoal(n.goal, b.key) : null, ...b.events.map((e) => eventRow(e)).filter(Boolean))));
    return [box];
  },
  live(b) {
    const [who, text] = activity(b.last), say = el("span", "", text), err = el("span", "err");
    say.setAttribute("role", "status");
    const stop = stopButton(`/api/tasks/${cur.id}/stop`, T("Stop now. Finished steps are kept, and you can resume later."), err);
    const line = el("div", "live", pair(who), say, ticking(b.last.ts), stop, err);
    const quiet = el("p", "stale", T("Nothing new for over half an hour. If the window running this task was closed, take it over with:"), " ", el("code", "", `harness resume ${cur.id} --force`));
    return now() - b.last.ts > 2100 ? [line, quiet] : [line];
  },
  learning() { return [el("div", "live", pair("claude"), el("span", "", T("Claude is noting what the team learned")))]; },
  questions(b) {
    const form = el("form", "callout questions", el("h3", "", N(b.questions.length, "One question before the work starts", "{n} questions before the work starts")));
    b.questions.forEach((q, i) => {
      const own = el("input", "own"), set = el("fieldset", "", el("legend", "", q.question));
      own.type = "text"; own.placeholder = T("Something else"); own.setAttribute("aria-label", T("Something else"));
      for (const o of q.options) {
        const r = el("input"); r.type = "radio"; r.name = "q" + i; r.value = o; r.checked = o === q.suggested;
        r.onchange = () => { own.value = ""; };
        set.append(el("label", "", r, el("span", "", o), o === q.suggested ? el("em", "", T("Suggested")) : null));
      }
      own.oninput = () => { for (const r of set.querySelectorAll("[type=radio]")) r.checked = own.value.trim() ? false : r.value === q.suggested; };
      set.append(own);
      form.append(set);
    });
    const go = el("button", "btn", T("Go with the suggestions")), err = el("span", "err");
    form.append(el("div", "acts", go, err));
    const given = () => [...form.querySelectorAll("fieldset")].map((s) => s.querySelector(".own").value.trim() || s.querySelector(":checked")?.value || "");
    form.oninput = () => { go.textContent = given().every((a, i) => a === b.questions[i].suggested) ? T("Go with the suggestions") : T("Start with these answers"); };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const answers = given();
      go.disabled = true; err.textContent = "";
      try { await api(`/api/tasks/${cur.id}/answer`, { answers }); refresh(); } catch (e) { err.textContent = problem(e); go.disabled = false; }
    };
    return [form];
  },
  paused(b) {
    const go = el("button", "btn", T("Resume")), err = el("span", "err");
    go.onclick = async () => {
      go.disabled = true; err.textContent = "";
      try { await api(`/api/tasks/${cur.id}/resume`, {}); refresh(); } catch (e) { err.textContent = problem(e); go.disabled = false; }
    };
    const acts = el("div", "acts", go);
    if (b.at || b.over > now()) {
      const auto = el("button", "link", b.at ? T("Stay paused") : T("Resume by itself at {time}", { time: when(b.over) }));
      auto.onclick = async () => { auto.disabled = true; try { await api(`/api/tasks/${cur.id}/auto-resume`, { on: !b.at }); refresh(); } catch (e) { err.textContent = problem(e); auto.disabled = false; } };
      go.textContent = T("Resume now");
      acts.append(auto);
    }
    acts.append(err);
    return [el("div", "callout", el("h3", "", icon("pause", "st paused"), T("Paused")), el("p", "", fromServer(b.why)),
      el("p", "", b.at ? T("Carries on by itself at {time}, if this dashboard is running then. Finished steps are kept.", { time: when(b.at) }) : T("Finished steps are kept.")), acts)];
  },
  undo(b) {
    const box = el("div", "undo"), id = cur.id, err = el("span", "err");
    const ask = el("button", "link", icon("undo"), b.undone ? T("Bring the changes back") : T("Undo this task's changes"));
    const call = (preview) => api(`/api/tasks/${id}/undo`, { redo: b.undone, preview });
    const start = () => { err.textContent = ""; ask.disabled = false; box.replaceChildren(ask, err); };
    ask.onclick = async () => {
      ask.disabled = true; err.textContent = "";
      let plan;
      try { plan = await call(true); } catch (e) { err.textContent = problem(e); ask.disabled = false; return; }
      const any = plan.write.length + plan.delete.length;
      const go = el("button", "btn", b.undone ? T("Bring back") : T("Undo changes")), no = el("button", "link", any ? T("Cancel") : T("Close")), bad = el("span", "err");
      no.onclick = () => { start(); ask.focus(); };
      go.onclick = async () => {
        go.disabled = no.disabled = true; bad.textContent = "";
        try { await call(false); refresh(); } catch (e) { bad.textContent = problem(e); go.disabled = no.disabled = false; }
      };
      const list = undoList(plan);
      box.replaceChildren(el("div", "callout", el("h3", "", b.undone ? T("Bring this task's changes back?") : T("Put the folder back to how it was before this task?")),
        any ? null : el("p", "", T("There is nothing to put back.")), list ? el("pre", "", list) : null, el("div", "acts", any ? go : null, no, bad)));
      (any ? go : no).focus();
    };
    start();
    return [box];
  },
  result(b) {
    const out = [];
    if (!b.ok) out.push(el("p", "verdict", icon("x", "st bad"), T("The goal was not met")));
    out.push(markdown(b.text || (b.ok ? T("Done.") : T("No result was recorded."))));
    const copy = el("button", "link", icon("copy"), el("b", "", T("Copy")));
    copy.lastChild.style.fontWeight = "inherit";
    copy.onclick = async () => {
      let ok = true;
      try { await navigator.clipboard.writeText(b.text || ""); } catch { ok = false; }
      copy.lastChild.textContent = ok ? T("Copied") : T("Couldn't copy");
      setTimeout(() => { copy.lastChild.textContent = T("Copy"); }, 1600);
    };
    if (b.claims.length) {
      const box = el("details", "sources", el("summary", "", el("span", "", T("Sources")), el("span", "snip", tally(b.claims)), icon("chevron", "chev")));
      remember(box, "sources", false, () => box.append(claimList(b.claims)));
      out.push(box);
    }
    if (b.tried) {
      const p = b.tried, bad = p.outcome !== "works", shots = Object.values(p.files).filter((f) => f.kind === "image").length;
      const box = el("details", "sources", el("summary", "", bad ? icon(p.outcome === "problems" ? "x" : "ask", p.outcome === "problems" ? "st bad" : "st paused") : icon("check", "st ok"), el("span", "", T(TRIED[p.outcome])),
        el("span", "snip", bad && p.why ? oneLine(p.why) : comma([shots && N(shots, "{n} screenshot", "{n} screenshots"), p.not_tried.length && N(p.not_tried.length, "{n} thing not verified", "{n} things not verified")].filter(Boolean))), icon("chevron", "chev")));
      remember(box, "tried", false, () => box.append(tryoutView(p)));
      out.push(box);
    }
    if (b.ok && b.unchecked) out.push(el("p", "unchecked", T("{who} did this alone, so nobody else checked it. For a second look, add a verify command or give the task to both.", worker())));
    if (b.ok && b.solo) out.push(el("p", "unchecked", b.tried?.outcome === "works" ? T("Your verify command accepted this and a separate conversation tried it out. Claude didn't look at it.")
      : T("Your verify command accepted this and Claude didn't look at it, so anything the tests don't cover is unchecked.")));
    const after = el("div", "after", copy);
    if (b.cwd) {
      const again = el("button", "link", icon("folder"), T("New task in this folder"));
      again.onclick = () => { $("#verify").value = cur.task.options.verify || ""; useFolder(b.cwd); location.hash = "new"; };
      after.append(again);
    }
    const used = b.used || {}, some = Object.keys(used).length;
    after.append(el("span", "", [T("Took {time}", { time: dur(b.took) }), some ? "Claude " + times(used.claude?.calls || 0) : null,
      used.antigravity ? "Antigravity " + times(used.antigravity.calls) : null].filter(Boolean).join(" · ")));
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

function drawPanel(c) {
  const { task, nodes, events, usage = {} } = c, way = wayOf(c);
  const files = new Map();
  for (const e of events) if (e.phase === "evidence") for (const how of ["added", "modified", "deleted"])
    for (const f of e.payload[how]) files.set(f, how === "modified" && files.get(f) === "added" ? "added" : how);
  if (!changed("panel", [task, nodes, [...files], usage, events.filter((e) => ["propose", "replan", "takeover", "review"].includes(e.phase)).length])) return;
  const panel = $("#panel"), top = panel.scrollTop, open = ["running", "paused", "waiting"].includes(task.status);
  panel.replaceChildren(el("h2", "", T("Plan")));

  const root = nodes.find((n) => !n.parent_id);
  const draw = (parent) => {
    const kids = nodes.filter((n) => n.parent_id === parent.id);
    for (const n of kids) {
      const status = n.status === "running" && !(task.status === "running") ? "paused" : n.status;
      const b = el("button", "todo-item", statusIcon(status), el("span", "", stepTitle(n.goal)));
      b.style.paddingLeft = 8 + (n.depth - 1) * 16 + "px";
      b.title = T(STATUS_WORD[status]) + ": " + n.goal;
      b.onclick = () => jump("n" + n.id);
      panel.append(b);
      draw(n);
    }
    // steps in the current plan that haven't started
    const plan = events.findLast((e) => e.node_id === parent.id && (e.phase === "propose" || e.phase === "replan") && e.payload.subgoals.length);
    if (!open || !plan || parent.status !== "running") return;
    for (const g of plan.payload.subgoals.slice(kids.filter((n) => n.kind !== "repair" && n.created_at >= plan.ts).length)) {
      const w = el("div", "todo-item waiting", statusIcon("todo"), el("span", "", stepTitle(g)));
      w.title = g;
      w.style.paddingLeft = 8 + parent.depth * 16 + "px";
      panel.append(w);
    }
  };
  if (way.direct && root) {
    const s = way.took ? "failed" : root.status === "running" && task.status !== "running" ? "paused" : root.status;
    const b = el("button", "todo-item", statusIcon(s), el("span", "", T("Straight to Antigravity")));
    b.onclick = () => jump("d" + root.id);
    panel.append(b);
  }
  const planned = !way.took || events.findLastIndex((e) => e.phase === "propose") > events.findLastIndex((e) => e.phase === "takeover");
  if (way.direct && !way.took && root) draw(root);
  else if (!planned) panel.append(el("p", "quiet", open ? T("Claude is still planning.") : T("No plan yet.")));
  else if (!root || (!root.kind && open)) panel.append(el("p", "quiet", task.status === "waiting" ? T("Work starts after you answer.") : task.status === "paused" ? T("No plan yet.") : alone(task.options) ? T("Doing it in one step") : T("Claude is still planning.")));
  else if (root.kind === "split") draw(root);
  else {
    const b = el("button", "todo-item", statusIcon(root.status === "running" && task.status !== "running" ? "paused" : root.status), el("span", "", T("Doing it in one step")));
    b.onclick = () => jump("n" + root.id);
    panel.append(b); draw(root);
  }

  const facts = el("dl"), fact = (k, v, more) => facts.append(el("dt", "", k), el("dd", "", v, more ? el("small", "", more) : null));
  const spent = (u) => comma([times(u.calls), dur(u.seconds)]), ended = ["succeeded", "failed"].includes(task.status);
  if (task.options.route) {
    if (ended) fact(T("Accepted by"), task.status === "failed" ? T("Not accepted") : judge(task, way));
    const cl = usage.claude, by = Object.entries(cl?.by || {}).filter(([k]) => WHAT[k]).map(([k, n]) => T(WHAT[k], { n }));
    fact("Claude", cl ? spent(cl) : ended ? T("Not used") : T("Not used so far"), by.join(lang === "zh" ? "、" : ", "));
    if (!task.options.mock) fact("Antigravity", usage.antigravity ? spent(usage.antigravity) : ended ? T("Not used") : T("Not used so far"));
    if (usage.verify) fact(T("Verify command"), spent(usage.verify));
    panel.append(el("h2", "", T("How it was done")));
    const why = whyText(way);
    if (why) panel.append(el("p", "why", why));
    panel.append(facts);
  }

  if (task.cwd) {
    panel.append(el("h2", "", T("Files changed")));
    if (!files.size) panel.append(el("p", "quiet", T("None so far.")));
    const ul = el("ul", "files"), all = [...files].sort();
    for (const [f, how] of all.slice(0, 40)) { const name = el("span", "", f); name.title = f; ul.append(el("li", "", name, el("span", "how", how === "added" ? T("new") : how === "deleted" ? T("deleted") : T("edited")))); }
    panel.append(ul);
    if (all.length > 40) panel.append(el("p", "quiet", T("and {n} more", { n: all.length - 40 })));
  }

  panel.append(el("h2", "", T("Details")));
  const dl = el("dl"), add = (k, v) => dl.append(el("dt", "", k), el("dd", "", v));
  add(T("Status"), T(STATUS_WORD[task.status]));
  add(T("Started"), when(task.created_at));
  add(T("Time"), task.finished_at ? dur(task.finished_at - task.created_at) : ticking(task.created_at));
  if (task.cwd) add(T("Folder"), task.cwd);
  if (task.options.verify) add(T("Verify"), el("code", "", task.options.verify));
  const by = whoOf(task.options), models = task.options.models || {};
  add(T("Who does it"), whoOptions()[by].name);
  if (models.claude && by !== "antigravity") add(T("Claude model"), modelName(models.claude));
  if (models.antigravity && ["auto", "team", "antigravity"].includes(by)) add(T("Antigravity model"), models.antigravity);
  add(T("Task id"), el("code", "", task.id));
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
  const btn = el("button", "act", active ? T("Retire") : T("Restore")), err = el("p", "err");
  btn.onclick = async () => {
    btn.disabled = true;
    try { await api(`/api/${kind}/${x.id}/${verb}`, {}); refresh(); } catch (e) { err.textContent = problem(e); btn.disabled = false; }
  };
  const hist = el("ul", "hist");
  for (const h of x.history) {
    const li = el("li", "", el("time", "", when(h.ts)), (HIST[h.action] ? T(HIST[h.action]) : h.action) + (h.detail ? (lang === "zh" ? "：" : ": ") + fromServer(h.detail) : ""));
    if (h.task_id) { const a = el("a", "", T("open task")); a.href = "#task=" + h.task_id; li.append(" ", a); }
    hist.append(li);
  }
  const d = el("details", "", el("summary", "", T("History"), icon("chevron", "chev")), hist);
  remember(d, key, false);
  return el("div", "item", el("div", "", el("p", "text", text), el("p", "when", ...[].concat(whenText)), el("p", "facts", facts), d, err), btn);
}
function split(box, list, make, noun) {
  const active = list.filter((x) => x.status === "active"), rest = list.filter((x) => x.status !== "active");
  if (active.length) box.append(el("div", "list", ...active.map(make)));
  if (rest.length) {
    const d = el("details", "retired", el("summary", "", T("{n} retired", { n: rest.length }), icon("chevron", "chev")), el("div", "list", ...rest.map(make)));
    remember(d, noun + "-retired", !active.length);
    box.append(d);
  }
}
function drawLessons(lessons, checks) {
  const box = $("#lessons");
  box.replaceChildren(el("h2", "", T("Lessons")),
    el("p", "", T("After each task Claude looks back at what happened and keeps what is worth remembering. Lessons that fit are used when planning the next task.")));
  if (!lessons.length) box.append(el("div", "blank", T("No lessons yet. The first ones appear after a task finishes.")));
  split(box, lessons, (l) => {
    const facts = [l.uses ? N(l.uses, "Used in {n} task, {wins} succeeded", "Used in {n} tasks, {wins} succeeded", { wins: l.wins }) : T("Not used yet")];
    if (l.reinforced) facts.push(N(l.reinforced, "confirmed {n} time", "confirmed {n} times"));
    for (const c of l.checks.filter((x) => x.status === "active")) facts.push(N(c.catches, "enforced by a check that caught {n} problem", "enforced by a check that caught {n} problems"));
    return item("lessons", l, l.text, T("When: {what}", { what: l.applies_when }), comma(facts), "l" + l.id);
  }, "lessons");

  box.append(el("h3", "sub", T("Automatic checks")),
    el("p", "lead", T("Lessons turned into rules the harness checks by itself after every Antigravity run. Claude creates one when a written lesson wasn't enough to stop a mistake.")));
  if (!checks.length) box.append(el("div", "blank", T("No checks yet. You can add one with:"), " ", el("code", "", "harness checks add")));
  split(box, checks, (c) => {
    const sp = c.spec;
    const what = c.kind === "forbid" ? [T("Forbids"), " ", el("code", "", sp.pattern), " ", T("in"), " ", el("code", "", sp.glob.join(", "))]
      : [T("Requires"), " ", el("code", "", sp.path), sp.contains.length ? " " + T("mentioning {words}", { words: sp.contains.join(", ") }) : "", ...(sp.pattern ? [" " + T("matching") + " ", el("code", "", sp.pattern)] : [])];
    if (c.applies_when) what.push(comma(["", T("when: {what}", { what: c.applies_when })]));
    if (c.scope !== "global") what.push(comma(["", T("only in {folder}", { folder: c.scope.replace(/^project:/, "") })]));
    const learned = c.history.some((h) => h.action === "add" && h.task_id);
    return item("checks", c, c.message, what, comma([N(c.runs, "Ran {n} time", "Ran {n} times"), N(c.catches, "caught {n} problem", "caught {n} problems"), learned ? T("created by Claude") : T("added by hand")]), "c" + c.id);
  }, "checks");
}

// ---- scorecard ----------------------------------------------------------------------
function barChart(title, values, { max, fmt, color }) {
  const W = 360, H = 170, L = 38, B = 22, TOP = 10, slot = (W - L) / values.length, bw = Math.max(2, Math.min(34, slot * .6));
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${title}: ${values.map(fmt).join(", ")}` });
  for (const f of [0, .5, 1]) {
    const y = TOP + (H - TOP - B) * (1 - f);
    s.append(svg("line", { x1: L, x2: W, y1: y, y2: y, stroke: "var(--line)" }), svg("text", { x: L - 8, y: y + 4, "text-anchor": "end" }, fmt(max * f)));
  }
  const every = Math.ceil(values.length / 15);
  values.forEach((v, i) => {
    const mid = L + slot * (i + .5), h = (H - TOP - B) * (v / max);
    s.append(svg("rect", { x: mid - bw / 2, y: H - B - h, width: bw, height: h, rx: Math.min(3, bw / 2), fill: color }, svg("title", {}, T("Round {n}", { n: i + 1 }) + ": " + fmt(v))));
    if (i % every === 0) s.append(svg("text", { x: mid, y: H - 6, "text-anchor": "middle" }, String(i + 1)));
  });
  return el("div", "", el("h3", "", title), s);
}

let roundMock = null;
function drawScorecard(card) {
  const box = $("#score"), wide = box.querySelector(".wide")?.scrollLeft;
  box.replaceChildren(el("h2", "", T("Scorecard")),
    el("p", "", T("A practice round gives the team the same tasks in fresh folders and grades them on the outcome. Run one now and then to see whether the lessons help.")));

  const btn = el("button", "btn", card.running ? T("Round running") : T("Run practice round")), err = el("span", "err");
  btn.disabled = card.running;
  const mock = el("input"); mock.type = "checkbox";
  mock.disabled = !config.agy_configured;
  mock.title = whoOptions().mock.text;
  mock.checked = roundMock ?? !config.agy_configured;
  mock.onchange = () => { roundMock = mock.checked; };
  btn.onclick = async () => {
    btn.disabled = true; err.textContent = "";
    try { await api("/api/practice", { mock: mock.checked }); refresh(); } catch (e) { err.textContent = problem(e); btn.disabled = false; }
  };
  const bar = el("div", "runbar", btn);
  if (card.running) {
    const r = card.rounds.findLast((x) => x.status === "running");
    bar.append(pair("claude"), el("span", "hint", T("{done} of {n} tasks graded", { done: r.n, n: card.suite.length })),
      stopButton("/api/practice/stop", T("Stop this round. Tasks already graded are kept."), err));
  } else bar.append(el("label", "pill toggle", mock, T("Test run")), el("span", "hint", N(card.suite.length, "{n} task per round", "{n} tasks per round")));
  box.append(bar, err);

  const rounds = card.rounds.filter((r) => r.n);
  if (!card.running && card.rounds[card.rounds.length - 1]?.status === "stopped")
    box.append(el("p", "fine", T("The latest round stopped early, by hand or because Claude or Antigravity couldn't work. The numbers below leave it out.")));
  if (!rounds.length) { box.append(el("div", "blank", card.running ? T("Results appear here as each task is graded.") : T("No practice rounds yet."))); return; }

  // an unfinished round would drag the comparison down
  const done = rounds.filter((r) => r.status === "finished"), last = done[done.length - 1], prev = done[done.length - 2];
  if (last) {
    const stat = (v, k, d, upIsGood, unit = "", digits = 0) => {
      const b = el("div", "stat", el("b", "", v), el("span", "", k));
      if (d != null && Math.abs(d) >= .05) b.append(el("span", (d > 0) === upIsGood ? "better" : "worse", T(d > 0 ? "up {n}" : "down {n}", { n: Math.abs(d).toFixed(digits) + unit })));
      return b;
    };
    box.append(el("div", "stats",
      stat(Math.round(last.pass_rate * 100) + "%", T("passed in the latest round"), prev && (last.pass_rate - prev.pass_rate) * 100, true, T(" points")),
      stat(last.avg_runs.toFixed(1), T("Antigravity runs per task"), prev && last.avg_runs - prev.avg_runs, false, "", 1),
      stat(last.overconfident, T("wrongly thought they had passed"), prev && last.overconfident - prev.overconfident, false),
      stat(last.lessons_active, T("lessons known at the start"))));
    box.append(el("div", "charts",
      barChart(T("Pass rate by round"), done.map((r) => r.pass_rate), { max: 1, fmt: (v) => Math.round(v * 100) + "%", color: "var(--ok)" }),
      barChart(T("Antigravity runs per task"), done.map((r) => r.avg_runs), { max: Math.max(1, ...done.map((r) => r.avg_runs)), fmt: (v) => v.toFixed(1), color: "var(--agy)" })));
  }

  const head = el("tr", "", el("th", "", T("Task")));
  rounds.forEach((r, i) => { const th = el("th", "", T("Round {n}", { n: i + 1 })); th.title = (r.label ? r.label + ", " : "") + new Date(r.started_at * 1000).toLocaleString(locale()); head.append(th); });
  const t = el("table", "matrix", head), titles = Object.fromEntries(card.suite.map((x) => [x.id, x.title]));
  for (const pid of card.practice_ids) {
    const tr = el("tr", "", el("td", "", titles[pid] || pid));
    for (const r of rounds) {
      const x = r.results.find((y) => y.practice_id === pid), td = el("td");
      if (x) {
        const a = el(x.task_id ? "a" : "span", "", statusIcon(x.passed ? "succeeded" : "failed"), x.runs);
        if (x.task_id) a.href = "#task=" + x.task_id;
        a.title = x.notes || "";
        a.setAttribute("aria-label", comma([x.passed ? T("Passed") : T("Failed"), T("{n} runs", { n: x.runs })]));
        td.append(a);
      }
      tr.append(td);
    }
    t.append(tr);
  }
  const scroll = el("div", "wide", t);
  box.append(el("h3", "grid-h", T("Results by task")), scroll, el("p", "fine", T("The number is how many Antigravity runs it took. Click a result to open that task.")));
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
let folder = "";
function fields() {
  const v = $("#verify").value.trim();
  for (const [id, text, on] of [["cwd", folder ? base(folder) : T("Folder"), folder], ["verify", v || T("Verify"), v]]) {
    $("#b-" + id).classList.toggle("set", !!on);
    $("#b-" + id).querySelector("span").textContent = text;
  }
  $("#b-cwd").title = folder || T("The folder the team works in");
}
function useFolder(path) {
  folder = path; $("#formerr").textContent = ""; fields();
  const note = $("#rules-note");
  note.hidden = true;
  if (path) api("/api/rules?path=" + encodeURIComponent(path)).then(({ cut }) => {
    if (folder !== path || !cut.length) return;
    note.textContent = cutText(cut); note.hidden = false;
  }).catch(() => {});  // only a hint: starting the task reports a folder that can't be read
}
function openVerify(open) {
  $("#f-verify").hidden = !open;
  $("#b-verify").setAttribute("aria-expanded", open);
  if (open) $("#verify").focus();
}
$("#b-verify").onclick = () => openVerify($("#f-verify").hidden);
$("#verify").oninput = fields;
$("#verify").onkeydown = (e) => { if ((e.key === "Enter" && !e.isComposing) || e.key === "Escape") { e.preventDefault(); openVerify(false); goal.focus(); } };

/** A menu under `button`. `items`: {name, text, path, on, ok, pick}, a string for a heading, or null for a line. */
let closeMenu = () => {};
function openMenu(button, items) {
  const wasOpen = button.getAttribute("aria-expanded") === "true";
  closeMenu();
  if (wasOpen) return;
  const menu = el("div", "menu"), ac = new AbortController(), on = { signal: ac.signal };
  menu.setAttribute("role", "menu");
  for (const x of items) {
    if (!x) { menu.append(el("hr")); continue; }
    if (typeof x === "string") { menu.append(el("h3", "", x)); continue; }
    const b = el("button", "", el("b", "", x.name), x.on ? icon("check") : null, x.text ? el("small", x.path ? "path" : "", x.text) : null);
    b.type = "button";
    b.setAttribute("role", x.on === undefined ? "menuitem" : "menuitemradio");
    if (x.on !== undefined) b.setAttribute("aria-checked", !!x.on);
    if (x.path) b.title = x.text;
    b.disabled = x.ok === false;
    b.onclick = () => { closeMenu(); button.focus(); x.pick(); };
    menu.append(b);
  }
  closeMenu = () => { menu.remove(); ac.abort(); button.setAttribute("aria-expanded", "false"); closeMenu = () => {}; };
  document.body.append(menu);
  button.setAttribute("aria-expanded", "true");
  const at = button.getBoundingClientRect(), below = innerHeight - at.bottom - 18, h = menu.offsetHeight;
  menu.style.left = Math.max(12, Math.min(at.left, innerWidth - menu.offsetWidth - 12)) + "px";
  if (h > below && at.top > below) { menu.style.maxHeight = at.top - 18 + "px"; menu.style.bottom = innerHeight - at.top + 6 + "px"; }
  else { menu.style.maxHeight = below + "px"; menu.style.top = at.bottom + 6 + "px"; }
  const all = [...menu.querySelectorAll("button:enabled")];
  (all.find((b) => b.getAttribute("aria-checked") === "true") || all[0])?.focus({ preventScroll: true });
  menu.addEventListener("keydown", (e) => {
    const i = all.indexOf(document.activeElement), to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: all.length - 1 }[e.key];
    if (to !== undefined) { e.preventDefault(); all.at(to % all.length).focus(); }
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeMenu(); button.focus(); }
    if (e.key === "Tab") closeMenu();
  });
  addEventListener("pointerdown", (e) => { if (!menu.contains(e.target) && !button.contains(e.target)) closeMenu(); }, on);
  addEventListener("resize", () => closeMenu(), on);
  addEventListener("hashchange", () => closeMenu(), on);
}

// Who does the task. Chosen anew for each one, starting from the usual choice.
function whoOptions() {
  const agy = config?.agy_configured, cli = config?.backend !== "api", off = " " + T("Antigravity isn't connected.");
  return {
    auto: { name: T("Automatic"), ok: agy, text: T("Small tasks with a verify command go to Antigravity first, and Claude steps in only when needed. For the rest, Claude plans and checks.") + (agy ? "" : off) },
    team: { name: T("Both together"), ok: agy, text: T("Claude always plans and checks, Antigravity does the work.") + (agy ? "" : off) },
    claude: { name: T("Claude alone"), ok: cli, text: cli ? T("Claude does the work itself, with your Claude Code skills and plugins. Antigravity isn't used.") : T("Needs Claude Code. The harness is set to use the Claude API.") },
    antigravity: { name: T("Antigravity alone"), ok: agy, text: T("Goes straight to Antigravity. Uses none of your Claude allowance.") + (agy ? "" : off) },
    mock: { name: T("Test run"), ok: true, text: T("Only tests that the harness runs. Claude plans and checks, but nobody does the work, so no file changes and there is no real result.") },
  };
}
const whoOf = (o) => (o.mock ? "mock" : o.who || "team");
/** The choices for a new task. Without going direct, "auto" would be the same as "team". */
const choices = () => Object.entries(whoOptions()).filter(([id]) => id !== "auto" || config?.direct_first);
const usual = () => choices().find(([, o]) => o.ok)[0];
function drawWho() {
  const b = $("#b-who"), away = $("#unattended").checked;
  b.querySelector("span").textContent = who ? whoOptions()[who].name : "";
  b.classList.toggle("set", !!who && who !== "auto" && who !== usual());
  $("#away").hidden = who === "antigravity";  // it never asks, and there is no Claude limit to wait for
  $("#away-note").hidden = !away || who === "antigravity";
  $("#away-note").textContent = who === "claude"
    ? T("After a Claude usage limit this task carries on by itself and uses your new allowance, as long as this dashboard is running.")
    : T("Runs without you: Claude decides unclear points itself. After a usage limit it carries on by itself and uses your new allowance, as long as this dashboard is running.");
}
$("#b-who").onclick = () => {
  const items = choices().map(([id, o]) => ({ ...o, on: id === who, pick: () => { who = id; drawWho(); } }));
  openMenu($("#b-who"), [...items.slice(0, -1), null, items.at(-1)]);
};
$("#unattended").onchange = drawWho;

// The folder: recent ones in a menu, any other one in the chooser.
$("#b-cwd").onclick = () => {
  const recent = [...new Set(tasks.filter((t) => t.cwd && !/^\[practice:/.test(t.goal)).map((t) => t.cwd))].slice(0, 6);
  if (folder && !recent.includes(folder)) recent.unshift(folder);
  openMenu($("#b-cwd"), [
    ...(recent.length ? [T("Recent folders"), ...recent.map((p) => ({ name: base(p), text: p, path: true, on: p === folder, pick: () => useFolder(p) })), null] : []),
    { name: T("Choose another folder…"), pick: () => choose(folder) },
    ...(folder ? [{ name: T("No folder"), text: T("For questions and research that need no files."), pick: () => useFolder("") }] : []),
  ]);
};
/** A folder chooser. The browser's own can't tell a page the full path, so the harness lists the folders. */
async function choose(start) {
  const box = $("#picker"), form = el("form"), err = el("p", "err"), dirs = el("div", "dirs"), places = el("div", "places"), acts = el("div", "acts");
  const path = el("input"), use = el("button", "btn", T("Use this folder"));
  let here = null;
  path.spellcheck = false; path.autocomplete = "off"; path.setAttribute("aria-label", T("Folder path"));
  use.disabled = true;
  const plain = (cls, text, go, ...kids) => { const b = el("button", cls, ...kids, el("span", "", text)); b.type = "button"; b.onclick = go; return b; };
  const buttons = () => acts.replaceChildren(plain("link", T("New folder"), name, icon("plus")), plain("link", T("Cancel"), () => box.close()), use);
  async function go(to, quiet) {
    let d;
    try { d = await api("/api/folders?path=" + encodeURIComponent(to)); }
    catch (e) { if (quiet && to) return go(""); err.textContent = problem(e); return; }
    here = d; path.value = d.path; err.textContent = ""; use.disabled = false;
    use.textContent = T("Use {name}", { name: base(d.path) });
    places.replaceChildren(plain("link", T("Home"), () => go(d.home)), ...(d.drives.length > 1 ? d.drives.map((x) => plain("link", x, () => go(x))) : []));
    dirs.replaceChildren(...(d.parent ? [plain("", T("Up one level"), () => go(d.parent), icon("up"))] : []),
      ...d.folders.map((f) => plain("", f.name, () => go(f.path), icon("folder"))),
      ...(d.folders.length ? [] : [el("p", "", T("No folders in here. You can use this one."))]),
      ...(d.more ? [el("p", "", T("and {n} more", { n: d.more }))] : []));
    dirs.scrollTop = 0;
    buttons();
  }
  function name() {
    if (!here) return;
    const input = el("input"), make = async () => {
      try { await go((await api("/api/folders", { parent: here.path, name: input.value })).path); use.focus(); } catch (e) { err.textContent = problem(e); }
    };
    input.placeholder = T("Name of the new folder"); input.setAttribute("aria-label", input.placeholder);
    input.onkeydown = (e) => {
      if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); make(); }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); buttons(); }
    };
    acts.replaceChildren(input, plain("link", T("Cancel"), buttons), plain("btn", T("Create"), make));
    input.focus();
  }
  path.oninput = () => { use.disabled = !path.value.trim(); use.textContent = here && path.value === here.path ? T("Use {name}", { name: base(here.path) }) : T("Open"); };
  path.onkeydown = (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); go(path.value); } };
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (path.value !== here?.path) { await go(path.value); return; }  // typed, not opened yet
    useFolder(here.path); box.close();
  };
  box.onclose = () => (folder ? goal : $("#b-cwd")).focus();
  form.append(el("h2", "", T("Choose a folder")), el("div", "where", path), places, dirs, err, acts);
  box.replaceChildren(form);
  buttons();
  box.showModal();
  await go(start, true);
  use.focus();
}

$("#newtask").onsubmit = async (ev) => {
  ev.preventDefault();
  const err = $("#formerr"), cwd = folder, verify = $("#verify").value.trim();
  if ($("#go").disabled) return;
  if (verify && !cwd) { err.textContent = T("The verify command needs a folder to run in. Choose one first."); choose(""); return; }
  const away = $("#unattended").checked && who !== "antigravity";
  $("#go").disabled = true; err.textContent = "";
  try {
    const { task_id } = await api("/api/tasks", { goal: goal.value.trim(), cwd: cwd || null, verify, mock: who === "mock", who: who === "mock" ? "team" : who, questions: away ? "assume" : "ask", auto_resume: away });
    goal.value = ""; grow();
    $("#unattended").checked = false; who = usual(); drawWho();  // chosen anew for each task
    openVerify(false);
    location.hash = "task=" + task_id;
  } catch (e) {
    err.textContent = problem(e);
  }
  ready();
};

// ---- settings -----------------------------------------------------------------------
const EFFORT = { low: "low", medium: "medium", high: "high", xhigh: "very high", max: "maximum" };
const FAMILY = { opus: "Opus", sonnet: "Sonnet", haiku: "Haiku", fable: "Fable" };
/** "claude-opus-5-6" is shown as "Opus 5.6", and "opus" as "Opus". */
function modelName(m) {
  if (FAMILY[m]) return FAMILY[m];
  const x = m.match(/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?$/);
  return x ? `${FAMILY[x[1]] || x[1]} ${x[2]}${x[3] ? "." + x[3] : ""}` : m;
}
function drawSettings(s) {
  const box = $("#settings"), saved = el("p", "saved"), OTHER = "\n";  // no model can have that name
  saved.setAttribute("role", "status");
  const save = async (change, control) => {
    saved.className = "saved"; saved.textContent = "";
    try {
      s = await api("/api/settings", change);
      changed("settings", s);
      saved.textContent = T("Saved. Used from the next task on.");
      await loadConfig();
      return true;
    } catch (e) { saved.className = "saved bad"; saved.textContent = problem(e); control.reset(); return false; }
  };
  const row = (name, text, control, key) => {
    const fixed = s.locked[key];
    for (const c of [control, ...control.querySelectorAll("select")]) if (c.matches("select, input")) c.setAttribute("aria-label", name);
    if (fixed) for (const c of [control, ...control.querySelectorAll("*")]) c.disabled = true;
    return el("div", "setting", el("div", "", el("b", "", name), el("p", "", fixed ? T("Fixed by the environment variable {name}.", { name: fixed }) : text)), el("div", "control", control));
  };
  const select = (options, value, pick) => {
    const e = el("select", "", ...options.map(([v, text]) => { const o = el("option", "", text); o.value = v; return o; }));
    e.value = value;
    e.reset = () => { e.value = value; };
    e.onchange = async () => { const v = e.value; if (await pick(v, e) !== false) value = v; };
    return e;
  };
  const toggle = (key) => {
    const e = el("input", "switch");
    e.type = "checkbox"; e.checked = s[key]; e.setAttribute("role", "switch");
    e.reset = () => { e.checked = !e.checked; };
    e.onchange = () => save({ [key]: e.checked }, e);
    return e;
  };
  /** A list of models, with room to type one that isn't on it. */
  const models = (key, options, value) => {
    const wrap = el("div", "control"), own = el("input");
    own.type = "text"; own.hidden = true; own.placeholder = T("Model name"); own.setAttribute("aria-label", T("Model name"));
    if (!options.some(([v]) => v === value)) options = [[value, key === "model" ? modelName(value) : value], ...options];
    const list = select([...options, [OTHER, T("Another model…")]], value, (v, e) => {
      own.hidden = v !== OTHER;
      if (v === OTHER) { own.focus(); return false; }
      return save({ [key]: v }, e);
    });
    own.reset = () => {};
    own.onchange = async () => { if (own.value.trim() && await save({ [key]: own.value.trim() }, own)) { const said = saved.textContent; drawSettings(s); $("#settings .saved").textContent = said; } };
    wrap.append(list, own);
    return wrap;
  };
  const claude = s.backend === "api"
    ? [["claude-opus-5-6", "Opus 5.6"], ["claude-sonnet-5-6", "Sonnet 5.6"], ["claude-haiku-5-5", "Haiku 5.5"], ["claude-fable-5-2", "Fable 5.2"]]
    : [["opus", T("Opus, latest version")], ["sonnet", T("Sonnet, latest version")], ["haiku", T("Haiku, latest version")], ["fable", T("Fable, latest version")]];
  const agyRow = (names, text) => row(T("Model"), text, models("agy_model", [["", T("Antigravity chooses")], ...names.map((n) => [n, n])], s.agy_model || ""), "agy_model");
  const agy = agyRow([], s.agy_configured ? T("Asking Antigravity for its models…") : T("Antigravity isn't connected."));
  const theme = select([["", T("Same as the system")], ["light", T("Light")], ["dark", T("Dark")]], document.documentElement.dataset.theme || "", (v) => { document.documentElement.dataset.theme = v; store.set("theme", v); });
  const language = select([["zh", "繁體中文"], ["en", "English"]], lang, (v) => { if (v !== lang) $("#lang").click(); });
  box.replaceChildren(el("h2", "", T("Settings")), el("p", "", T("Models and behaviour are saved in harness.toml, so the command line and Claude Desktop use them too. Tasks already running keep what they started with.")), saved,
    el("h3", "sub", "Claude"),
    row(T("Model"), s.backend === "api" ? T("Billed to your Anthropic API key.") : T("Opus suits planning and checking. Sonnet and Haiku are faster and use less of your plan. Fable may be billed separately, depending on your plan."), models("model", claude, s.model), "model"),
    row(T("Effort"), T("Higher thinks longer and uses more of your plan."), select(s.efforts.map((e) => [e, T(EFFORT[e])]), s.effort, (v, e) => save({ effort: v }, e)), "effort"),
    el("h3", "sub", "Antigravity"), agy,
    el("h3", "sub", T("How the team works")),
    row(T("Small tasks go straight to Antigravity"), T("Adds the choice Automatic: a small task with a verify command starts without a plan from Claude. Claude steps in when the command fails or can't be trusted. You can still choose who does each task."), toggle("direct_first"), "direct_first"),
    row(T("Try out the result"), T("Before a task counts as done, a new conversation opens the result and uses it like its user would, and keeps screenshots or output. One more run per task, and one more Claude call when Claude plans the task."), toggle("tryout"), "tryout"),
    row(T("Learn from tasks"), T("After each task Claude looks back and keeps useful lessons. One more Claude call per task."), toggle("learn"), "learn"),
    row(T("Check cited sources"), T("For research, opens the pages an answer cites and checks that they say so."), toggle("check_sources"), "check_sources"),
    row(T("Make tasks undoable"), T("Saves the folder before a task changes it."), toggle("restore_points"), "restore_points"),
    el("h3", "sub", T("This page")),
    row(T("Theme"), "", theme), row(T("Language"), "", language),
    el("p", "fine", T("Settings file: {path}", { path: s.file })));
  if (s.agy_configured) api("/api/agy-models").catch(() => []).then((names) => {
    if (agy.isConnected) agy.replaceWith(agyRow(names, names.length ? T("These are the models your Antigravity account offers.") : T("Antigravity's list of models couldn't be read. You can type a name.")));
  });
}

// ---- start --------------------------------------------------------------------------
function speak(next) {
  lang = next;
  document.documentElement.lang = lang === "zh" ? "zh-Hant" : "en";
  // data-t names what to translate in index.html; the English original is kept on first use
  for (const e of document.querySelectorAll("[data-t]")) for (const what of e.dataset.t.split(" ")) {
    const key = "en" + what.replace(/\W/g, "");
    e.dataset[key] ??= what === "text" ? e.textContent : e.getAttribute(what);
    if (what === "text") e.textContent = T(e.dataset[key]); else e.setAttribute(what, T(e.dataset[key]));
  }
  $("#lang").textContent = lang === "zh" ? "English" : "繁體中文";
  fields();
  drawWho();
  if (config) drawConfig();
}
$("#lang").onclick = () => {
  const at = $("#scroller").scrollTop;
  speak(lang === "zh" ? "en" : "zh");
  store.set("lang", lang);
  for (const k in drawn) delete drawn[k];  // draw everything again in the new language
  if (cur) { cur.blocks.clear(); $("#task").replaceChildren(); }
  heading(); drawTasks();
  if (page === "task" && cur.task) drawTask();
  refresh().then(() => { $("#scroller").scrollTop = at; });
};
speak(store.get("lang") || (/^zh/i.test(navigator.language) ? "zh" : "en"));
if (narrow() || store.get("sidebar") === "0") $("#app").classList.add("side-off");
addEventListener("hashchange", route);
route();
