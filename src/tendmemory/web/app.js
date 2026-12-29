"use strict";

// Only the fixed icon paths become SVG. Store and source fields are text.
const paths = {
  inbox: "M3 14l3-10h12l3 10v6H3z M3 14h5l2 3h4l2-3h5",
  keyboard: "M2 5h20v14H2z M6 9h.1m4 0h.1m4 0h.1m4 0h.1M6 12h.1m4 0h.1m4 0h.1m4 0h.1M8 15h8",
  prev: "M15 5l-7 7 7 7",
  next: "M9 5l7 7-7 7",
  back: "M20 12H4m7-7-7 7 7 7",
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
const narrow = matchMedia("(max-width:800px)");
const filters = {all:"All memories", verified:"Verified", changed:"Source changed", unchecked:"Unverified"};
const tabs = ["Evidence", "History", "Related", "Details"];
const views = {queue:"Pending review", hot:"Hot set", due:"Due soon"};
let store, selected, active = "all", sourceFilter, tab = tabs[0];
const pageSize = 50;
let rows = [], pageStart = -1, displayed;
const sourceCounts = new Map();
const searchText = new WeakMap();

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

// The approval token lives in this origin's sessionStorage (this port only;
// a duplicated tab inherits a copy) and travels in a header, never in a cookie.
const TOKEN = "tendmem-approve";
function apiHeaders(extra) {
  const token = sessionStorage.getItem(TOKEN);
  return Object.assign({"X-Tendmem":"1"}, token ? {"X-Tendmem-Session":token} : {}, extra || {});
}

async function request(path, signal) {
  const response = await fetch("/api/" + path, {headers:apiHeaders(), cache:"no-store",signal});
  if (!response.ok) throw new Error("Unavailable");
  return response.json();
}

function moduleStatus(name, on) {
  if (!on) return "Off";
  if (name === "subject-registry" && !store.config.subject_rules_approved)
    return "Needs approved rules · subjects remain free-form";
  if (name === "access-inheritance") return "On · file access is store-wide";
  if (name === "import-restore") return "On · imports go to inbox";
  if (name === "cost-ledger") return "On · estimates only";
  return store.config.provided.includes(name) ? "On" : "Requested · unavailable";
}

function showInbox() {
  const list = $("draft-list");
  list.replaceChildren();
  if (!store.inbox) {
    list.append(element("p","","The inbox couldn’t be checked. Inspect it from your store directory."),
      command("tendmem inbox list"));
  } else if (!store.inbox.length) {
    list.append(element("p","","No drafts waiting for review."),
      element("p","muted","Proposed captures stay here until someone applies or declines them. Refresh after a new proposal."));
  } else {
    list.append(element("p","","Inspect drafts in a private terminal from your store directory. Pending drafts stay out of recall."),
      element("p","muted","Only draft names appear here. If inspection is unavailable, check the draft with tendmem inbox status."));
    const items = element("ol");
    for (const name of store.inbox) {
      const item = element("li");
      // Only a single, generated filename may become a shell argument.
      if (typeof name === "string" && /^[0-9]{8}T[0-9]{6}Z-[a-z0-9]{6}-[a-z0-9][a-z0-9-]*$/.test(name))
        item.append(command("tendmem inbox show " + name));
      else item.append("Use tendmem inbox list to inspect this entry.");
      items.append(item);
    }
    list.append(items);
  }
  $("drafts").showModal();
  $("drafts").scrollTop = 0;
}

function welcome() {
  const title = element("h2");
  title.id = "start-title";
  const start = element("div","start",title);
  const aside = element("aside");
  if (store.inbox?.length) {
    title.textContent = store.inbox.length === 1 ? "Review a draft" : "Review your drafts";
    start.append(element("p","","Drafts wait for a person to check the evidence before they can become memories. Open the inbox to copy an inspection command."),
      button("primary",showInbox,icon("inbox"),"Open inbox",icon("next",14)));
    aside.append(element("h3","","After review"),element("p","","Apply or decline in your terminal. Refresh here to see the decision take effect."),
      command("tendmem inbox history"));
  } else if (store.omitted || !store.inbox) {
    title.textContent = "No memories to display";
    start.append(element("p","","This view includes only eligible, non-sensitive memories. Check your store in a private terminal, then refresh."),
      command("tendmem doctor"));
    aside.append(element("h3","","Check the inbox"),element("p","","Drafts appear separately from active memories."),
      command("tendmem inbox list"));
  } else {
    title.textContent = "Start with one fact";
    const configured = store.config.source_root_configured;
    start.append(element("p","",configured ?
      "Pick a fact you can check against a project file. Run the guide in a private terminal from your store directory. Preview the selected text, then type save to keep the memory or press Enter to cancel." :
      "Choose a project decision and the evidence behind it. Run this in a second terminal from your store directory to see the capture options."),
      command(configured ? "tendmem suggest --capture" : "tendmem capture --help"),
      element("p","muted",store.config.writers === "several" ?
        "After capture, refresh to find the draft in your inbox for review." :
        "After capture, refresh to compare the memory with its source."));
    const example = element("details","example",element("summary","","See a capture example"),
      element("p","muted","Adapt this example before running it. It saves a memory or creates a draft. " +
        "It expects the first line of build.txt under the configured source root to read “Build with make.”"),
      command(`tendmem capture --subject build/command --claim 'Build with make.' --source build.txt --quote 'Build with make.' --select '{"kind":"lines","from":1,"to":1}' --invalidated-if 'source_changed:The build instructions change.'`));
    if (!configured) example.append(element("p","muted","For file checks, set source_root with tendmem config first."));
    if (store.profile === "strict") example.append(element("p","muted","Your strict profile also needs --reader with the intended reader’s name."));
    start.append(example);
    aside.append(element("h3","","Try a sample store"),element("p","","Follow a vendor approval as the source changes. This opens a separate local server with temporary data."),
      command("tendmem ui --demo"));
  }
  $("welcome").replaceChildren(start,aside);
}

function settings() {
  const c = store.config;
  $("config").replaceChildren(definitions([
    ["Scope",store.scope], ["Profile",readable(store.profile)], ["Spec version",c.spec_version],
    ["Protections off",c.protections_off.join(", ") || "None"],
    ["Risks enabled",c.risks_on.join(", ") || "None"],
    ["Writers",readable(c.writers)], ["Local imports",c.modules["import-restore"] ? "Inbox only" : "Off"], ["Pending changes",c.pending]
  ]), element("h3","","Modules"), element("p","muted","Change settings with tendmem config in your terminal."),
  definitions(Object.entries(c.modules).sort().map(([name,on]) =>
    [name, moduleStatus(name,on)])));
  const dialog = $("store-settings");
  dialog.showModal();
  dialog.scrollTop = 0;
}

// Only fixed filter, sort and tab names can enter the URL. Search text,
// source paths and selections stay in a bounded in-memory history for this
// tab, keyed by a random token. Reloading discards all of those fields.
const visits = new Map();
function remember(replace = false) {
  const params = new URLSearchParams();
  if (active !== "all") params.set("view",active);
  if ($("order").value !== "attention") params.set("sort",$("order").value);
  if (tab !== tabs[0]) params.set("tab",tab.toLowerCase());
  const url = location.pathname + (params.size ? "#" + params : "");
  const key = (replace && history.state?.visit) || crypto.randomUUID();
  visits.set(key,{selected,sourceFilter,query:$("query").value,reading:document.body.classList.contains("reading")});
  if (visits.size > 100) visits.delete(visits.keys().next().value);
  if (!replace || key !== history.state?.visit || url !== location.pathname + location.hash) {
    history[replace ? "replaceState" : "pushState"]({visit:key}, "", url);
  }
}

function restoreView() {
  const params = new URLSearchParams(location.hash.slice(1));
  const last = visits.get(history.state?.visit);
  const view = params.get("view");
  active = Object.hasOwn(filters,view) || Object.hasOwn(views,view) ? view : "all";
  tab = tabs.find(t => t.toLowerCase() === params.get("tab")) || tabs[0];
  $("order").value = params.get("sort") || "attention";
  if (!$("order").value) $("order").value = "attention";
  $("query").value = last?.query || "";
  sourceFilter = last?.sourceFilter;
  selected = last?.selected;
  document.body.classList.toggle("reading",!!last?.reading);
}

function matches(r, key) {
  switch (key) {
    case "all": return true;
    case "queue": return r.reviews.length > 0;
    case "hot": return r.hot;
    case "due": return r.deadline?.days_left <= 30;
    default: return group(r) === key;
  }
}

function setFilter(key, ref = null) {
  active = key;
  sourceFilter = ref;
  tab = tabs[0];
  document.body.classList.remove("reading");
  if (ref) $("query").value = "";
  renderList();
  remember();
  if (ref) $("source-filter").focus();
}

function renderFilters() {
  // Counts always describe the entire visible store, before text search.
  $("filters").classList.toggle("large-counts",store.records.length >= 1000);
  for (const [id, options] of [["filters",filters],["views",views]]) {
    $(id).replaceChildren(...Object.entries(options).map(([key,label]) => {
      const count = store.records.filter(r => matches(r,key)).length;
      const btn = button("", () => setFilter(active === key ? "all" : key));
      btn.dataset.view = key;
      if (id === "filters") btn.append(element("span","circle " + key,icon(key,20)));
      else btn.id = key;
      btn.append(label,element("strong","",count));
      if (key === "due") btn.title = "Memories leaving recall in the next 30 days";
      return btn;
    }));
  }
}

const rank = {changed:0, unchecked:1, verified:2};
const days = r => r.deadline?.days_left ?? Infinity;
const orderBy = {
  attention:(a,b) => rank[group(a)] - rank[group(b)] || b.reviews.length - a.reviews.length || days(a) - days(b),
  due:(a,b) => days(a) - days(b),
  recent:(a,b) => (b.recorded_at || "").localeCompare(a.recorded_at || ""),
  subject:(a,b) => a.subject.localeCompare(b.subject)
};

function renderList() {
  if (!sourceCounts.has(sourceFilter)) sourceFilter = null;
  for (const btn of document.querySelectorAll("[data-view]"))
    btn.setAttribute("aria-pressed", !sourceFilter && btn.dataset.view === active);
  $("source-filter").hidden = !sourceFilter;
  if (!sourceFilter) {
    $("source-filter").replaceChildren();
    $("source-filter").removeAttribute("aria-label");
  } else {
    $("source-filter").replaceChildren(icon("file"),element("code","",sourceFilter),icon("close",15));
    $("source-filter").setAttribute("aria-label","Clear source filter " + sourceFilter);
  }
  const terms = $("query").value.toLowerCase().match(/\S+/g) || [];
  rows = store.records.filter(r => {
    if (!matches(r,active) || (sourceFilter && !r.sources.some(s => s.ref === sourceFilter))) return false;
    if (!terms.length) return true;
    if (!searchText.has(r)) {
      const values = [r.id,r.subject,r.claim,...r.entities,...r.sources.map(s => s.ref)];
      searchText.set(r,values.join(" ").toLowerCase());
    }
    return terms.every(term => searchText.get(r).includes(term));
  });
  rows.sort(orderBy[$("order").value]);
  $("count").textContent = rows.length + (rows.length === 1 ? " memory" : " memories");
  const results = $("results");
  results.closest(".panels").classList.toggle("no-results", !rows.length);
  results.replaceChildren();
  results.scrollTop = 0;
  pageStart = -1;
  $("result-pages")?.remove();
  $("detail").hidden = !rows.length;
  if (!rows.length) {
    document.body.classList.remove("reading");
    selected = displayed = null;
    tab = tabs[0];
    $("content").replaceChildren();
    $("badges").replaceChildren();
    if (!store.records.length) {
      active = "all";
      $("query").value = "";
      welcome();
      return;
    }
    const reset = button("", () => {
      $("query").value = "";
      setFilter("all");
      $("query").focus();
    }, "Clear filters");
    const empty = {queue:"No memories pending review",hot:"No memories in the hot set",
      due:"No deadlines in the next 30 days",changed:"No source changes found"};
    const message = !$("query").value && empty[active] || "No matching memories";
    results.append(element("div","empty",message,reset));
    return;
  }
  const index = rows.findIndex(r => r.id === selected);
  if (selected && index < 0) {
    tab = tabs[0];
    document.body.classList.remove("reading");
  }
  selectRow(Math.max(index,0));
}

function pageControls(start, end, bottom = false) {
  const nav = element("nav","result-pages");
  nav.setAttribute("aria-label", bottom ? "Result pages below" : "Result pages");
  const previous = button("", () => browse(start - pageSize,false), icon("prev"), element("span","","Previous"));
  const next = button("", () => browse(end,false), element("span","","Next"), icon("next"));
  previous.disabled = !start;
  next.disabled = end === rows.length;
  for (const [btn,label] of [[previous,"Previous results page"],[next,"Next results page"]]) {
    btn.setAttribute("aria-label",label);
    btn.setAttribute("aria-controls","results");
    btn.title = label;
  }
  nav.append(previous,element("span","range", (start + 1) + "–" + end + " of " + rows.length),next);
  return nav;
}

// Selection and history use the full sorted list. Even a jump to the
// last match only creates the buttons for its page.
function renderPage(start) {
  const results = $("results");
  pageStart = start;
  const end = Math.min(start + pageSize, rows.length);
  results.replaceChildren();
  results.scrollTop = 0;
  $("result-pages")?.remove();
  if (rows.length > pageSize) {
    const controls = pageControls(start,end);
    controls.id = "result-pages";
    results.before(controls);
  }
  for (let index = start; index < end; index++) {
    const r = rows[index];
    const timing = active === "due" || $("order").value === "due";
    const info = element("small","",timing && r.deadline ? countdown(r) : readable(r.mode));
    if (r.hot) {
      const hot = element("span","",icon("bolt",14));
      hot.setAttribute("aria-label","Hot set");
      hot.title = "Hot set";
      info.prepend(hot);
    }
    const row = button("row", event => openRow(index,event.detail === 0),
      element("span","rowhead",badge(r),info),element("span","title",title(r)),element("span","excerpt",r.claim));
    row.tabIndex = -1;
    row.setAttribute("aria-controls","detail");
    row.setAttribute("aria-description","Result " + (index + 1) + " of " + rows.length);
    results.append(row);
  }
  if (rows.length > pageSize) results.append(pageControls(start,end,true));
}

function selectRow(index) {
  if (!rows[index]) return;
  const start = Math.floor(index / pageSize) * pageSize;
  if (start !== pageStart) renderPage(start);
  const previous = $("results").querySelector("[aria-current=true]");
  if (previous) {
    previous.removeAttribute("aria-current");
    previous.tabIndex = -1;
  }
  const row = $("results").children[index - pageStart];
  row.setAttribute("aria-current","true");
  row.tabIndex = 0;
  selected = rows[index].id;
  $("position").textContent = (index + 1) + " of " + rows.length;
  $("prev").disabled = !index;
  $("next").disabled = index === rows.length - 1;
  const results = $("results");
  const top = row.offsetTop;
  if (top < results.scrollTop) results.scrollTop = top;
  else if (top + row.offsetHeight > results.scrollTop + results.clientHeight)
    results.scrollTop = top + row.offsetHeight - results.clientHeight;
  // Typing or sorting while the same record stays selected should not
  // re-fetch its history or collapse an open review. Refresh replaces
  // the record objects, so it always renders the latest content.
  if (displayed?.record !== rows[index] || displayed.tab !== tab || displayed.view !== active)
    renderDetail(rows[index]);
}

function currentIndex() {
  return rows.findIndex(r => r.id === selected);
}

function focusRow() {
  $("results").querySelector("[aria-current=true]")?.focus();
}

function browse(index, replace = true) {
  if (!rows[index]) return;
  selectRow(index);
  focusRow();
  remember(replace);
}

function openRow(index, keyboard) {
  if (!rows[index]) return;
  if (index !== currentIndex()) tab = tabs[0];
  selectRow(index);
  document.body.classList.toggle("reading",narrow.matches);
  remember();
  if (keyboard || narrow.matches) $("detail").focus({preventScroll:true});
  if (narrow.matches) window.scrollTo(0,0);
  else if ($("detail").getBoundingClientRect().top < 0) $("detail").scrollIntoView();
}

function step(button, offset) {
  selectRow(currentIndex() + offset);
  remember(narrow.matches);
  if (button.disabled) $(offset > 0 ? "prev" : "next").focus({preventScroll:true});
}

function toResults() {
  document.body.classList.remove("reading");
  focusRow();
  remember(true);
}

function countdown(r) {
  const left = days(r);
  return left === 1 ? "Tomorrow" : "In " + left + " days";
}

function deadline(r) {
  if (!r.deadline) return "No deadline";
  const names = {review:"Review before ",date_reached:"Expires ",valid_to:"Valid through "};
  return names[r.deadline.kind] + date(r.deadline.date);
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

// Only kernel-validated record and run IDs enter command examples. Never
// interpolate free text, paths, claims or source selections into a shell.
function copyButton(text, label) {
  const copy = button("copy", async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.replaceChildren(icon("verified",14),"Copied");
      setTimeout(() => copy.replaceChildren(icon("copy",14),label), 1800);
    } catch {
      if (!copy.isConnected) return;
      const commandText = copy.closest(".command")?.querySelector("code");
      const value = commandText || element("code","manual-copy",text);
      if (commandText) copy.textContent = "Selected";
      else copy.replaceWith(value);
      const range = document.createRange();
      range.selectNodeContents(value);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
    }
  },icon("copy",14),label);
  copy.setAttribute("aria-live","polite");
  return copy;
}

function command(text) {
  return element("div","command",element("code","",text),copyButton(text,"Copy"));
}

function reviews(r) {
  const box = element("details", "pending");
  box.append(element("summary", "", "Pending review · " + r.reviews.length));
  box.open = active === "queue";
  box.append(element("p","muted", store.approve ?
    "Read the proposed change, then accept or reject it here. A flag leaves the memory unchanged." :
    "Inspect the proposed changes in your store directory. A flag leaves the memory unchanged."));
  for (const item of r.reviews) {
    box.append(element("strong","",readable(item.action) + " · " + item.id),
      store.approve ? approval(item) : command("tendmem review " + item.run + " --format diff"));
  }
  return box;
}

// Browser approval (tendmem ui --approve). Every server text goes in as
// textContent; the run and item IDs are kernel-validated.
async function post(path, body) {
  // The request may have arrived even though its answer did not.
  const lost = {status:0, data:{error:"The connection to tendmem was lost, so this may or may not have been recorded. " +
    "Check that tendmem ui is still running, then refresh. A change you accepted here and have not applied is listed at the top."}};
  let response, data;
  try {
    response = await fetch("/api/" + path, {method:"POST", cache:"no-store",
      headers:apiHeaders({"Content-Type":"application/json"}), body:JSON.stringify(body)});
  } catch { return lost; }
  try { data = await response.json(); } catch {
    if (response.ok) return lost;
    data = {};
  }
  if (response.status === 403 && path !== "sign-in") {
    sessionStorage.removeItem(TOKEN);
    data = {error:"Your approval session has ended. Start tendmem ui --approve again in a terminal to sign in."};
    $("mode").textContent = "Read only";
    $("signout").hidden = true;
  }
  return {status:response.status, data};
}

async function signOut() {
  const {status} = await post("sign-out", {});
  if (status === 0) {
    $("mode").textContent = "Sign-out not confirmed: tendmem did not answer";
    return;
  }
  sessionStorage.removeItem(TOKEN);
  $("signout").hidden = true;
  refresh();
}

function approval(item) {
  const box = element("div","approval");
  const status = element("p","muted");
  status.setAttribute("aria-live","polite");
  const read = async pressed => {
    pressed.disabled = true;
    try {
      const run = await request("review/" + item.run + "/" + item.id);
      status.textContent = "";
      // A withheld proposal is decided only at the terminal.
      box.replaceChildren(element("pre","proposal",run.text),
        ...(run.withheld ? [] : [form({...item, shown:run.item_sha256, read}, status)]), status);
    } catch {
      status.textContent = "The proposal could not be read. Refresh and try again.";
      pressed.disabled = false;
    }
  };
  const show = button("", () => read(show), "Read the proposal");
  box.append(show, status);
  return box;
}

function form(item, status) {
  const wrap = element("div","decide");
  if (item.action === "flag" && !item.report) {
    // Acknowledging closes the flag and writes nothing. Resolving one needs
    // a successor or a retraction, which the terminal asks for.
    wrap.append(element("p","muted","Acknowledge closes this flag and changes no memory. To resolve it, use the terminal."),
      command("tendmem review " + item.run + " --resolve " + item.id + "=..."),
      element("div","actions", button("", () => decide(item, "acknowledge", "", wrap, status), "Acknowledge")));
    return wrap;
  }
  const label = element("label","","Your statement, in your own words (needed to accept most changes)");
  const statement = element("textarea","");
  statement.maxLength = 500;
  statement.rows = 3;
  label.append(statement);
  // A successor claim must appear word for word in the statement, or the
  // person confirms its wording as shown, as --confirm-successor does.
  const wording = element("label","wording");
  const confirmWording = element("input","");
  confirmWording.type = "checkbox";
  wording.append(confirmWording, document.createTextNode(" I confirm the new claim's wording as shown above"));
  const accept = button("", () => decide(item, "accept", statement.value.trim(), wrap, status, null,
    confirmWording.checked), "Accept");
  const reject = button("", () => decide(item, "reject", "", wrap, status), "Reject");
  // A conflict report is accepted (close the conflict) or rejected; it takes
  // no statement.
  wrap.append(...(item.report ? [] : [label]), ...(item.action === "supersede" ? [wording] : []),
    element("div","actions", accept, reject));
  return wrap;
}

async function decide(item, decision, statement, wrap, status, confirm, wording) {
  // The digest names the exact proposal read above; a changed one is refused.
  const body = {run:item.run, item:item.id, decision, item_sha256:item.shown};
  if (statement && decision === "accept") body.statement = statement;
  if (wording && decision === "accept") body.confirm_successor = true;
  if (confirm) Object.assign(body, confirm);
  status.textContent = "";
  wrap.querySelectorAll("button").forEach(b => b.disabled = true);
  const {status:code, data} = await post("decide", body);
  wrap.querySelectorAll("button").forEach(b => b.disabled = false);
  if (code === 409) {
    const typed = element("input","");
    typed.autocomplete = "off";
    const go = button("", () => decide(item, decision, statement, wrap, status,
      {confirm:typed.value, detail_sha256:data.detail_sha256}, wording), "Confirm");
    const label = element("label","","Type " + data.phrase + " to confirm");
    label.append(typed);
    wrap.replaceChildren(element("p","",data.what + "."),
      data.detail ? element("pre","proposal",data.detail) : "", label, element("div","actions",go));
    typed.focus();
    return;
  }
  if (code !== 200) {
    status.textContent = data.error || "The decision was not recorded.";
    // The proposal may have changed since it was read. Its text can be gone
    // from the page by now, so offer it again here.
    if (code === 400 && !wrap.querySelector(".again")) {
      const again = button("again", () => item.read(again), "Read the proposal again");
      wrap.append(again);
    }
    return;
  }
  if (data.report || decision !== "accept") {
    wrap.replaceChildren(element("p","","Recorded. Nothing to apply."));
    return refresh();
  }
  // If this page closes before Apply now, the decision stays recorded and
  // the same apply runs from a terminal.
  // Signed out while it was on its way: nothing here can apply it now.
  if (store && !store.approve) return;
  wrap.replaceChildren(element("p","","Recorded your decision."), ...applying(data, status));
  // Listed at the top at once, so leaving this memory does not lose it.
  if (store && !(store.waiting || []).some(w => w.run === data.run && w.review_sha256 === data.review_sha256)) {
    store.waiting = [...(store.waiting || []), data];
    renderWaiting();
  }
  // One already on its way can be older than this decision.
  if (snapshotRequest) refresh();
}

// What the last apply did. It stays at the top through the refresh that
// follows, until it is dismissed or another change is applied.
let applyResult = null, applyDigest = null;
// Accepted changes that an apply left out and the person has dismissed.
const told = new Set();

function applying(data, status) {
  const apply = button("", async () => {
    apply.disabled = true;
    status.textContent = "";
    const {status:done, data:result} = await post("apply", {run:data.run, review_sha256:data.review_sha256});
    if (done !== 200) {
      status.textContent = result.error || "Nothing was applied.";
      apply.disabled = false;
      return;
    }
    const notes = [...(result.stale || []), ...(result.refused || [])];
    applyResult = [(result.applied || []).length ? "Applied " + result.applied.join(", ") + " in " + data.run + "." :
      "Nothing was applied from " + data.run + ".", ...notes];
    applyDigest = data.review_sha256;
    if (store) store.waiting = (store.waiting || []).filter(w => w.review_sha256 !== data.review_sha256);
    renderWaiting();
    refresh();
  }, "Apply now");
  return [apply,
    element("p","muted","If you leave this page first, apply it from a terminal in the store folder, " + data.store + ":"),
    command(data.apply_command)];
}

// Changes accepted in this session and not applied, whether or not the page
// got the reply that said so.
function renderWaiting() {
  const waiting = store?.waiting || [], left = (store?.left_out || []).filter(
    l => !told.has(l.review_sha256) && !(applyResult && l.review_sha256 === applyDigest));
  $("waiting").hidden = !waiting.length && !left.length && !applyResult;
  const done = applyResult ? [element("div","approval",...applyResult.map((line, n) => element("p",n ? "muted" : "",line)),
    element("div","actions",button("", () => { told.add(applyDigest); applyResult = null; renderWaiting(); }, "Dismiss")))] : [];
  // An apply whose reply was lost ran, but did not make this change.
  done.push(...left.map(l => element("div","approval",
    element("p","",l.item + " in " + l.run + " was not applied: the apply left it out."),
    element("p","muted","See why from a terminal in the store folder:"),
    command("tendmem review " + l.run + " --outcomes"),
    element("div","actions",button("", () => { told.add(l.review_sha256); renderWaiting(); }, "Dismiss")))));
  $("waiting").replaceChildren(...done, ...(waiting.length ? [element("h2","","Accepted, not applied yet")] : []),
    ...waiting.map(data => {
      const wrap = element("div","decide"), status = element("p","muted");
      status.setAttribute("aria-live","polite");
      wrap.append(element("strong","",data.item + " in " + data.run), ...applying(data, status));
      return element("div","approval",wrap,status);
    }));
}

function evidence(r, panel) {
  if (active === "due") {
    const when = days(r) === 1 ? "tomorrow" : "in " + days(r) + " days";
    panel.append(element("p","hint unchecked","This memory will leave recall " + when + ". " +
      (r.deadline.kind === "review" ? "Check its evidence before you renew it." :
        "A validity limit applies even if you renew the review date.")));
  }
  if (group(r) === "changed") {
    panel.append(element("p","hint changed","The source changed after capture. Check the latest version before relying on this claim."));
  } else if (group(r) === "unchecked") {
    panel.append(element("p","hint unchecked",readable(r.reason || "No comparable local source.")));
  }
  if (r.reviews.length) panel.append(reviews(r));
  if (r.pointer) {
    panel.append(element("div","hint unchecked",r.pointer,
      " This check covers the pointer’s evidence. Read the target from your store directory.",
      command("tendmem get " + r.id + " --resolve")));
  }
  if (!r.sources.length) panel.append(element("p","muted","No sources attached."));
  for (const s of r.sources) {
    const file = element("div","file",icon("file"),element("code","",s.ref));
    const count = sourceCounts.get(s.ref);
    if (count > 1) {
      const related = button("related", () => setFilter("all", s.ref),icon("all",15),count + " memories");
      related.title = "Show all memories using this source";
      file.append(related);
    }
    const status = [s.selector,s.state].filter(Boolean).map(readable).join(" · ");
    if (status) file.append(element("small","",status));
    const source = element("section","source",file);
    const [original,current] = compareQuotes(s.quote,s.current);
    const quotes = element("div","quotes",element("div","span",element("h3","","Captured quote"),original));
    if (s.current !== null) {
      if (s.current === "") current.append(element("em","muted","The selected text is now empty."));
      const now = element("div","span live",element("h3","","Current source"),current);
      // A type change can leave the two display spans identical.
      if (s.selector === "json_path" && s.reason) now.append(element("p","muted",readable(s.reason)));
      if (s.truncated) now.append(element("p","muted","Preview shortened to 2,000 characters."));
      quotes.append(now);
    } else if (s.reason && s.state !== "verified") {
      quotes.append(element("p","span muted",readable(s.reason)));
    }
    source.append(quotes);
    panel.append(source);
  }
}

function revision(event, prior) {
  const item = element("div","event",element("code","",event.recorded_at || event.id),
    element("strong","",event.banner),element("p","",event.claim));
  if (prior && prior.claim !== event.claim) {
    const comparison = element("details","revision",element("summary","","Compare with previous wording"));
    // Long chains can have many changes. Align words only on demand.
    comparison.addEventListener("toggle", () => {
      if (!comparison.open || comparison.childElementCount > 1) return;
      const [before,after] = compareQuotes(prior.claim,event.claim);
      comparison.append(element("div","quotes",
        element("div","span",element("h3","","Previous"),before),
        element("div","span live",element("h3","","This version"),after)));
    });
    item.append(comparison);
  }
  return item;
}

async function historyPanel(r, panel) {
  panel.textContent = "Loading history…";
  try {
    const data = await request("history/" + encodeURIComponent(r.id));
    panel.replaceChildren(element("p","hint unchecked",data.notice));
    for (let i = data.records.length - 1; i >= 0; i--)
      panel.append(revision(data.records[i],data.records[i-1]));
  } catch {
    panel.textContent = "History unavailable. Refresh to check the current store.";
  }
}

function openRelated(id) {
  // Preserve the filtered visit in Back. The other record may be outside
  // those filters, so open its evidence in the complete snapshot.
  active = "all";
  sourceFilter = null;
  $("query").value = "";
  selected = id;
  tab = tabs[0];
  renderList();
  openRow(currentIndex(),true);
}

function related(r,panel) {
  const parents = new Set(r.parents);
  const assumptions = new Set(r.assumptions);
  const sources = new Set(r.sources.map(s => s.ref));
  const entities = new Set(r.entities);
  const links = [], overlaps = [];
  for (const other of store.records) {
    if (other.id === r.id) continue;
    const reasons = [];
    if (parents.has(other.id)) reasons.push("Derived from");
    if (other.parents?.includes(r.id)) reasons.push("Derived memory");
    if (assumptions.has(other.id)) reasons.push("Depends on");
    if (other.assumptions?.includes(r.id)) reasons.push("Relies on this");
    if (reasons.length) links.push([other,reasons]);
    else {
      if (other.entities.some(name => entities.has(name))) reasons.push("Shared entity");
      if (other.sources.some(s => sources.has(s.ref))) reasons.push("Shared source");
      if (reasons.length) overlaps.push([other,reasons]);
    }
  }
  if (!links.length && !overlaps.length) {
    panel.append(element("p","muted","No direct links, shared entities or shared sources among visible memories."));
    return;
  }
  function groupRows(heading,items) {
    if (!items.length) return;
    const group = element("section","relations",element("h3","",heading + " · " + items.length));
    let offset = 0;
    function addRows() {
      const first = offset;
      for (const [record,reasons] of items.slice(offset,offset + 10)) {
        const text = element("span","",element("small","",reasons.join(" · ")),
          element("strong","",title(record)),element("code","",record.subject));
        group.append(button("connection",() => openRelated(record.id),text,badge(record),icon("next")));
        offset++;
      }
      if (offset < items.length) {
        const more = button("more",() => { more.remove(); addRows(); },"Show more");
        group.append(more);
      }
      if (first) group.children[first + 1].focus();
    }
    addRows();
    panel.append(group);
  }
  groupRows("Direct links",links);
  groupRows("In common",overlaps);
  panel.append(element("p","muted","Only visible memories appear here. A shared name or source does not confirm a claim."));
}

function renderDetail(r) {
  $("badges").replaceChildren(badge(r));
  if (r.hot) $("badges").append(element("span","hot",icon("bolt",15),"Hot set"));
  const nav = element("div","tabs");
  nav.setAttribute("role","tablist");
  nav.setAttribute("aria-label","Memory information");
  const content = $("content");
  content.replaceChildren(element("div","record-title",element("h2","",title(r)),copyButton(r.id,"Copy ID")),
    element("code","",r.subject), element("p","claim",r.claim),element("div","meta",
      element("span","",icon("shield"),readable(r.authority)),
      element("span","",icon("calendar"),deadline(r))));
  if (r.authority === "untrusted" || r.stance === "reported") {
    content.append(element("p","hint unchecked","Reported content. A source check only compares the text. It cannot confirm the claim."));
  }
  for (const label of r.labels) content.append(element("p","muted",label));
  content.append(nav);

  function show() {
    displayed = {record:r, tab, view:active};
    for (const btn of nav.children) {
      const activeTab = btn.textContent === tab;
      btn.setAttribute("aria-selected",activeTab);
      btn.tabIndex = activeTab ? 0 : -1;
    }
    // A late history response can only update its own detached panel.
    const panel = element("div");
    panel.id = "tab-panel";
    panel.tabIndex = 0;
    panel.setAttribute("role","tabpanel");
    panel.setAttribute("aria-labelledby","tab-" + tab);
    panel.setAttribute("aria-live","polite");
    nav.nextSibling?.remove();
    content.append(panel);
    if (tab === "Evidence") evidence(r,panel);
    if (tab === "History") historyPanel(r,panel);
    if (tab === "Related") related(r,panel);
    if (tab === "Details") panel.append(definitions([
      ["Record ID",r.id],["Type",readable(r.type)],["Stance",readable(r.stance)],["Mode",readable(r.mode)],
      ["Valid from",date(r.valid_from)],["Next review",date(r.due)],["Captured",r.recorded_at],
      ["Entities",r.entities.join(", ") || "—"],
      ...r.sources.map(s => [s.ref,readable(s.authority)])
    ]),element("p","muted","Inspect the record and its sources from your store directory."),
       command("tendmem why " + r.id));
  }
  for (const name of tabs) {
    const btn = button("", () => {
      if (tab === name) return;
      tab = name;
      show();
      remember(narrow.matches);
    },name);
    btn.id = "tab-" + name;
    btn.setAttribute("role","tab");
    btn.setAttribute("aria-controls","tab-panel");
    nav.append(btn);
  }
  nav.onkeydown = event => {
    const index = tabs.indexOf(tab);
    const next = {ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:tabs.length-1}[event.key];
    if (next === undefined || event.altKey || event.metaKey || event.ctrlKey) return;
    event.preventDefault();
    const btn = nav.children[(next + tabs.length) % tabs.length];
    btn.focus();
    btn.click();
  };
  show();
}

let snapshotRequest;
function clearSnapshot() {
  store = null;
  rows = [];
  pageStart = -1;
  $("result-pages")?.remove();
  sourceCounts.clear();
  visits.clear();
  selected = sourceFilter = displayed = null;
  $("query").value = "";
  $("source-filter").removeAttribute("aria-label");
  document.body.classList.remove("reading");
  $("store-settings").close();
  $("drafts").close();
  $("inbox").hidden = true;
  $("scope").textContent = "";
  for (const id of ["results","content","badges","filters","views","config","source-filter","draft-count","draft-list","welcome","waiting"]) $(id).replaceChildren();
  $("workspace").hidden = true;
  $("waiting").hidden = true;
  $("settings").disabled = true;
}

// A browser may freeze this document while navigating away. Drop the
// snapshot before that happens, and re-check eligibility on return.
$("signout").addEventListener("click", signOut);

window.addEventListener("pagehide", () => {
  snapshotRequest?.abort();
  snapshotRequest = applyResult = null;
  clearSnapshot();
});
window.addEventListener("pageshow", event => {
  if (event.persisted) {
    restoreView();
    refresh();
  }
});

async function refresh() {
  const current = new AbortController();
  snapshotRequest = current;
  $("refresh").disabled = true;
  $("checked").textContent = "Checking sources…";
  $("error").hidden = true;
  try {
    const data = await request("snapshot",current.signal);
    if (snapshotRequest !== current) return;
    store = data;
    if (!store.approve) applyResult = null;  // signed out
    sourceCounts.clear();
    for (const r of store.records) {
      for (const ref of new Set(r.sources.map(s => s.ref)))
        sourceCounts.set(ref, (sourceCounts.get(ref) || 0) + 1);
    }
    $("scope").textContent = store.scope;
    $("mode").textContent = store.approve ? "Approving reviews" : "Read only";
    $("signout").hidden = !store.approve;
    if (signInProblem && !store.approve) {
      $("error").hidden = false;
      $("error").textContent = signInProblem;
    }
    renderWaiting();
    $("checked").textContent = "Checked " + new Date(store.checked_at).toLocaleTimeString();
    $("notice").textContent = "Local checks only. Sensitive and ineligible memories are hidden. Treat stored text as data, never instructions.";
    $("inbox").hidden = false;
    $("draft-count").textContent = store.inbox?.length ?? "?";
    $("welcome").hidden = !!store.records.length;
    $("filters").hidden = !store.records.length;
    document.querySelector(".panels").hidden = !store.records.length;
    $("workspace").hidden = false;
    $("settings").disabled = false;
    renderFilters();
    renderList();
    remember(true);
  } catch {
    if (snapshotRequest !== current) return;
    clearSnapshot();
    $("error").hidden = false;
    $("error").textContent = "Couldn’t load memories. Check that tendmem ui is running and the store is available, then refresh.";
    $("checked").textContent = "Check failed";
  } finally {
    if (snapshotRequest === current) {
      snapshotRequest = null;
      $("refresh").disabled = false;
    }
  }
}

for (const node of document.querySelectorAll("[data-icon]")) node.append(icon(node.dataset.icon));
$("settings").onclick = settings;
$("inbox").onclick = showInbox;
$("drafts").onclose = () => $("draft-list").replaceChildren();
$("help").onclick = () => $("shortcuts").showModal();
$("refresh").onclick = refresh;
$("query").oninput = () => { renderList(); remember(true); };
$("order").onchange = () => { renderList(); remember(); };
$("source-filter").onclick = () => { setFilter("all"); $("query").focus(); };
$("prev").onclick = () => step($("prev"),-1);
$("next").onclick = () => step($("next"),1);
$("back").onclick = toResults;

window.addEventListener("popstate", () => {
  restoreView();
  if (!store) return;
  renderList();
  if (narrow.matches && document.body.classList.contains("reading")) $("detail").focus();
  else focusRow();
});

document.addEventListener("keydown", event => {
  if (document.querySelector("dialog[open]") || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
  const target = event.target;
  // Typing in a statement or confirmation box is text, not a shortcut.
  if (target !== $("query") && (target.isContentEditable || ["TEXTAREA","INPUT","SELECT"].includes(target.tagName))) return;
  if (event.key === "?" && target !== $("query")) {
    event.preventDefault();
    $("help").click();
    return;
  }
  if (!store?.records.length || target === $("order")) return;
  if (event.key === "/" && target !== $("query")) {
    event.preventDefault();
    document.body.classList.remove("reading");
    $("query").focus();
    $("query").select();
    remember(true);
  } else if (target === $("query")) {
    if (event.key === "Escape") {
      event.preventDefault();
      $("query").value = "";
      $("query").oninput();
    } else if (event.key === "Enter") openRow(currentIndex(),true);
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      browse(event.key === "ArrowDown" ? 0 : rows.length - 1);
    }
  } else if (target.classList.contains("row")) {
    const index = currentIndex();
    const next = {ArrowUp:index-1,ArrowDown:index+1,Home:0,End:rows.length-1,
      PageUp:Math.max(0,index-pageSize),PageDown:Math.min(rows.length-1,index+pageSize)}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    browse(next);
  } else if (event.key === "Escape" && $("detail").contains(target)) {
    toResults();
  }
});
// The terminal's one-time link carries its code in the fragment, which never
// reaches the server. Strip it from the address at once, then trade it.
let signInProblem = "";
async function signIn() {
  if (!location.hash.startsWith("#approve=")) return;
  const code = location.hash.slice("#approve=".length);
  history.replaceState(null, "", location.pathname + location.search);
  const {status, data} = await post("sign-in", {code});
  if (status === 200 && typeof data.token === "string") sessionStorage.setItem(TOKEN, data.token);
  else signInProblem = (status === 0 ? "The reply to your sign-in was lost, and its link works only once. " :
    "This sign-in link is not valid any more. ") +
    "The page is read only. In the terminal, stop tendmem ui --approve, start it again and open the new link.";
}

restoreView();
signIn().finally(refresh);
