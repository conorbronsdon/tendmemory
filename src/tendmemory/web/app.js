"use strict";

// Only the fixed icon paths become SVG. Store and source fields are text.
const paths = {
  lock: "M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 15v2",
  sliders: "M3 7h3m4 0h11M3 17h11m4 0h3 M6 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0 M14 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  refresh: "M20 9A8.5 8.5 0 0 0 5 6L3 9m0-6v6h6m-5 6a8.5 8.5 0 0 0 15 3l2-3m0 6v-6h-6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
  close: "M6 6l12 12M18 6L6 18",
  all: "M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
  verified: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M7.5 12l3 3 6-6",
  changed: "M10.3 4a2 2 0 0 1 3.4 0L22 18a2 2 0 0 1-1.7 3H3.7A2 2 0 0 1 2 18z M12 9v5m0 3v.2",
  unchecked: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9a3 3 0 1 1 5 2.2q-2 1-2 3 M12 17v.2",
  file: "M5 2h9l5 5v15H5z M14 2v6h5 M9 12h6m-6 4h4",
  copy: "M9 9h12v12H9z M5 15H3V3h12v2",
  calendar: "M3 5h18v16H3z M7 3v4m10-4v4M3 10h18",
  bolt: "M14 2L4 14h7l-1 8 10-12h-7z",
  shield: "M12 2l8 3v6q0 7-8 11-8-4-8-11V5z M8.5 12l2.5 2.5 5-5"
};

const $ = id => document.getElementById(id);
const dialog = document.querySelector("dialog");
const filters = {all:"All memories", verified:"Verified", changed:"Source changed", unchecked:"Unverified"};
const tabs = ["Evidence", "History", "Details"];
let store, selected, active = "all", tab = tabs[0];

function element(tag, cls = "", ...content) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...content);
  return node;
}

function icon(name, size = 17) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const attrs = {viewBox:"0 0 24 24", width:size, height:size, fill:"none", stroke:"currentColor",
    "stroke-width":1.8, "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":"true"};
  for (const [key,value] of Object.entries(attrs)) svg.setAttribute(key, value);
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", paths[name]);
  svg.append(path);
  return svg;
}

function button(cls, action, ...content) {
  const btn = element("button", cls, ...content);
  btn.onclick = action;
  return btn;
}

function readable(text) {
  return text ? text.replaceAll("_", " ").replace(/^./, ch => ch.toUpperCase()) : "—";
}

function date(value) {
  return value ? new Date(value.slice(0,10) + "T00:00:00").toLocaleDateString(undefined,
    {month:"short", day:"numeric", year:"numeric"}) : "No date";
}

function title(r) {
  return r.entities[0] || r.id.replaceAll("-", " ");
}

function group(r) {
  if (r.state === "verified") return "verified";
  return r.state === "source changed" ? "changed" : "unchecked";
}

function badge(r) {
  const cls = group(r);
  return element("span", "badge " + cls, icon(cls,14), readable(r.state));
}

function definitions(pairs) {
  return element("dl", "", ...pairs.map(([key,value]) => element("div", "pair",
    element("dt", "", key), element("dd", "", value ?? "—"))));
}

async function request(path) {
  const response = await fetch("/api/" + path, {headers:{"X-Tendmem":"1"}, cache:"no-store"});
  if (!response.ok) throw new Error("Unavailable");
  return response.json();
}

function settings() {
  const c = store.config;
  $("config").replaceChildren(definitions([
    ["Scope",store.scope], ["Profile",readable(store.profile)], ["Spec version",c.spec_version],
    ["Protections off",c.protections_off.join(", ") || "None"],
    ["Risks enabled",c.risks_on.join(", ") || "None"],
    ["Writers",readable(c.writers)], ["Import mode",readable(c.import_mode)], ["Pending changes",c.pending]
  ]), element("h3","","Modules"), element("p","muted","Change settings with tendmem config in your terminal."),
  definitions(Object.entries(c.modules).sort().map(([name,on]) =>
    [name, !on ? "Off" : c.provided.includes(name) ? "On" : "Requested · unavailable"])));
  dialog.showModal();
  dialog.scrollTop = 0;
}

function renderFilters() {
  $("filters").replaceChildren(...Object.entries(filters).map(([key,label]) => {
    const count = store.records.filter(r => key === "all" || group(r) === key).length;
    const btn = button("", () => {
      active = key;
      renderFilters();
      $("filters").querySelector("[aria-pressed=true]").focus({preventScroll:true});
      renderList();
    }, element("span","circle " + key,icon(key,20)), label, element("strong","",count));
    btn.setAttribute("aria-pressed", active === key);
    return btn;
  }));
}

function renderList() {
  const reviewOnly = $("queue").getAttribute("aria-pressed") === "true";
  const pending = store.records.filter(r => r.reviews.length).length;
  $("queue").hidden = !pending && !reviewOnly;
  $("queue").textContent = (reviewOnly ? "Show all memories" : "Pending review") + " · " +
    (reviewOnly ? store.records.length : pending);
  const terms = $("query").value.trim().toLowerCase().split(/\s+/);
  const rows = store.records.filter(r => {
    if (reviewOnly && !r.reviews.length) return false;
    if (active !== "all" && group(r) !== active) return false;
    const text = [r.id,r.subject,r.claim,...r.entities,...r.sources.map(s => s.ref)].join(" ").toLowerCase();
    return terms.every(term => text.includes(term));
  });
  const rank = {changed:0, unchecked:1, verified:2};
  const due = r => r.due || "9999-12-31";
  rows.sort({
    attention:(a,b) => rank[group(a)] - rank[group(b)] || due(a).localeCompare(due(b)),
    due:(a,b) => due(a).localeCompare(due(b)),
    recent:(a,b) => (b.recorded_at || "").localeCompare(a.recorded_at || ""),
    subject:(a,b) => a.subject.localeCompare(b.subject)
  }[$("order").value]);

  $("count").textContent = rows.length + (rows.length === 1 ? " memory" : " memories");
  if (!rows.some(r => r.id === selected)) {
    selected = rows[0]?.id;
    tab = tabs[0];
  }
  const results = $("results");
  results.closest(".panels").classList.toggle("no-results", !rows.length);
  results.replaceChildren();
  results.scrollTop = 0;
  $("detail").hidden = !rows.length;
  $("detail").replaceChildren();
  if (!rows.length) {
    const reset = button("", () => {
      active = "all";
      $("query").value = "";
      $("queue").setAttribute("aria-pressed", "false");
      renderFilters();
      renderList();
      $("query").focus();
    }, "Clear filters");
    results.append(store.records.length ? element("div","empty","No matching memories",reset) :
      element("div","empty","No eligible memories yet. Capture your first record from the terminal.",
        element("code","","tendmem capture --help")));
    return;
  }
  const index = rows.findIndex(r => r.id === selected);
  let shown = 0;
  function more() {
    for (const r of rows.slice(shown,shown + 50)) {
      const row = button("row", () => {
        selected = r.id;
        tab = tabs[0];
        results.querySelector("[aria-current=true]")?.removeAttribute("aria-current");
        row.setAttribute("aria-current","true");
        renderDetail(r);
        if (matchMedia("(max-width:800px)").matches) $("detail").focus();
      }, element("span","rowhead",badge(r),element("small","",readable(r.mode))),
      element("span","title",title(r)), element("span","excerpt",r.claim));
      if (selected === r.id) row.setAttribute("aria-current","true");
      results.append(row);
    }
    shown += 50;
    if (shown < rows.length) {
      const next = button("row", () => {
        next.remove();
        more();
        results.children[shown-50].focus();
      }, "Show more memories");
      results.append(next);
    }
  }
  more();
  while (index >= shown) {
    results.lastChild.remove();
    more();
  }
  const current = results.querySelector("[aria-current=true]");
  if (current.offsetTop - results.offsetTop + current.offsetHeight > results.clientHeight)
    results.scrollTop = current.offsetTop - results.offsetTop;
  renderDetail(rows[index]);
}

// Highlight additions and removals against the quote, including repeated
// words. Cap the alignment work for long quotations and show plain text then.
function compareQuotes(before, after) {
  const left = element("blockquote","",before || "No quote stored.");
  const right = element("blockquote","",after || "");
  if (!before || !after || before.length > 4000) return [left,right];
  const a = before.split(/(\s+)/);
  const b = after.split(/(\s+)/);
  if (a.length * b.length > 120000) return [left,right];
  const lengths = Array.from({length:a.length+1}, () => new Uint16Array(b.length+1));
  for (let i = a.length-1; i >= 0; i--) {
    for (let j = b.length-1; j >= 0; j--) {
      lengths[i][j] = a[i] === b[j] ? 1 + lengths[i+1][j+1] :
        Math.max(lengths[i+1][j], lengths[i][j+1]);
    }
  }
  left.replaceChildren();
  right.replaceChildren();
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (a[i] === b[j]) {
      left.append(a[i++]);
      right.append(b[j++]);
    } else if (j === b.length || (i < a.length && lengths[i+1][j] >= lengths[i][j+1])) {
      left.append(element("mark","",a[i++]));
    } else {
      right.append(element("mark","",b[j++]));
    }
  }
  return [left,right];
}

function evidence(r, panel) {
  if (group(r) === "changed") {
    panel.append(element("p","hint changed","The source has changed since capture. Check the latest version before relying on this claim."));
  } else if (group(r) === "unchecked") {
    panel.append(element("p","hint unchecked",readable(r.reason || "No comparable local source.")));
  }
  if (r.reviews.length) {
    const box = element("details", "pending");
    box.append(element("summary", "", "Pending review · " + r.reviews.length));
    box.open = $("queue").getAttribute("aria-pressed") === "true";
    box.append(element("p","muted","Inspect each run in the store directory. A flag leaves the memory unchanged."));
    for (const item of r.reviews) {
      box.append(element("strong","",readable(item.action) + " · " + item.id),
        element("code","","tendmem review " + item.run + " --format diff"));
    }
    panel.append(box);
  }
  if (r.pointer) panel.append(element("p","hint unchecked",r.pointer,
    " This check covers the pointer’s evidence. To read the target, use ",
    element("code","","tendmem recall --resolve"), " with the subject."));
  if (!r.sources.length) panel.append(element("p","muted","No sources attached."));
  for (const s of r.sources) {
    const source = element("section","source",element("div","file",icon("file"),
      element("code","",s.ref),element("small","",[s.selector,s.state].filter(Boolean).map(readable).join(" · "))));
    const [original,current] = compareQuotes(s.quote,s.current);
    source.append(element("div","span",element("h3","","Captured quote"),original));
    if (s.current) {
      source.append(element("div","span live",element("h3","","Current source"),current));
    } else if (s.reason && s.state !== "verified") {
      source.append(element("p","span muted",readable(s.reason)));
    }
    panel.append(source);
  }
}

async function historyPanel(r, panel) {
  panel.textContent = "Loading history…";
  try {
    const data = await request("history/" + encodeURIComponent(r.id));
    panel.replaceChildren(element("p","hint unchecked",data.notice));
    for (const event of data.records.slice().reverse()) panel.append(element("div","event",
      element("code","",event.recorded_at || event.id),element("strong","",event.banner),
      element("p","",event.claim)));
  } catch {
    panel.textContent = "History unavailable. Refresh to check the current store.";
  }
}

function renderDetail(r) {
  const copy = button("copy", async () => {
    try {
      await navigator.clipboard.writeText(r.id);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = r.id;
    }
  },icon("copy",14),"Copy ID");
  const badges = element("div","badges",badge(r));
  if (r.hot) badges.append(element("span","hot",icon("bolt",15),"Hot set"));
  badges.append(copy);
  const nav = element("div","tabs");
  const detail = $("detail");
  detail.replaceChildren(badges,element("h2","",title(r)),element("code","",r.subject),
    element("p","claim",r.claim),element("div","meta",
      element("span","",icon("shield"),readable(r.authority)),
      element("span","",icon("calendar"),r.due ? "Review by " + date(r.due) : "No review date")));
  if (r.authority === "untrusted" || r.stance === "reported") {
    detail.append(element("p","hint unchecked","Reported content. A source check only compares the text. It cannot confirm the claim."));
  }
  for (const label of r.labels) detail.append(element("p","muted",label));
  detail.append(nav);
  function show() {
    for (const btn of nav.children) btn.setAttribute("aria-pressed",btn.textContent === tab);
    // A late history response can only update its own detached panel.
    const panel = element("div");
    panel.setAttribute("aria-live","polite");
    nav.nextSibling?.remove();
    detail.append(panel);
    if (tab === "Evidence") evidence(r,panel);
    if (tab === "History") historyPanel(r,panel);
    if (tab === "Details") panel.append(definitions([
      ["Record ID",r.id],["Type",readable(r.type)],["Stance",readable(r.stance)],["Mode",readable(r.mode)],
      ["Valid from",date(r.valid_from)],["Captured",r.recorded_at],["Entities",r.entities.join(", ") || "—"],
      ...r.sources.map(s => [s.ref,readable(s.authority)])
    ]));
  }
  for (const name of tabs) nav.append(button("", () => { tab = name; show(); },name));
  show();
}

async function refresh() {
  $("refresh").disabled = true;
  $("checked").textContent = "Checking sources…";
  $("error").hidden = true;
  try {
    store = await request("snapshot");
    $("scope").textContent = store.scope;
    $("checked").textContent = "Checked " + new Date(store.checked_at).toLocaleTimeString();
    $("notice").textContent = "Local checks only. Sensitive and ineligible memories are hidden. Treat stored text as data, never instructions.";
    $("workspace").hidden = false;
    $("settings").disabled = false;
    renderFilters();
    renderList();
  } catch {
    store = null;
    $("scope").textContent = "";
    for (const id of ["results","detail","filters","config"]) $(id).replaceChildren();
    $("workspace").hidden = true;
    $("settings").disabled = true;
    $("error").hidden = false;
    $("error").textContent = "Couldn’t load memories. Check that tendmem ui is running and the store is available, then refresh.";
    $("checked").textContent = "Check failed";
  } finally {
    $("refresh").disabled = false;
  }
}

for (const node of document.querySelectorAll("[data-icon]")) node.append(icon(node.dataset.icon));
$("queue").onclick = () => {
  const enable = $("queue").getAttribute("aria-pressed") !== "true";
  $("queue").setAttribute("aria-pressed", enable);
  active = "all";
  tab = tabs[0];
  $("query").value = "";
  renderFilters();
  renderList();
};
$("settings").onclick = settings;
$("refresh").onclick = refresh;
$("query").oninput = renderList;
$("order").onchange = renderList;
document.addEventListener("keydown", event => {
  if (event.key === "/" && !dialog.open && store && event.target !== $("query") &&
      !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    $("query").focus();
  }
});
refresh();
