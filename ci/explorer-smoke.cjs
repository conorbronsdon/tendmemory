// Optional end-to-end check. Requires tendmem on PATH and Playwright with Chromium.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const assert = require("node:assert/strict");

async function checkLayout(page, name) {
  const overflow = await page.evaluate(() => {
    const targets = document.querySelectorAll("body, #filters, #views, .list, .reader, #content, .source, .command, #welcome, #drafts, .tools");
    return Array.from(targets).filter(el => el.scrollWidth > el.clientWidth + 1)
      .map(el => el.id || el.className || el.localName);
  });
  assert.deepEqual(overflow, [], "Overflow at " + name + " in " + overflow.join(", "));
  if (process.env.SCREENSHOTS)
    await page.screenshot({path:process.env.SCREENSHOTS + "/" + name + ".png",fullPage:true});
}

async function keyboard(page) {
  await page.keyboard.press("?");
  await page.waitForSelector("#shortcuts[open]");
  await page.keyboard.press("Escape");
  await page.keyboard.press("/");
  assert.equal(await page.evaluate(() => document.activeElement.id), "query");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("End");
  assert.equal(await page.innerText("#position"), "3 of 3");
  await page.keyboard.press("ArrowUp");
  assert.equal(await page.innerText("#position"), "2 of 3");
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "detail");
  await page.focus("#tab-Evidence");
  await page.keyboard.press("ArrowRight");
  await page.waitForSelector(".event");
  await page.keyboard.press("End");
  assert.equal(await page.innerText("[role=tab][aria-selected=true]"), "Details");
  assert.match(await page.innerText("#tab-panel .command"), /tendmem why /);
  await page.keyboard.press("Home");
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => document.activeElement.getAttribute("aria-current")), "true");
  await page.keyboard.press("Home");
  await page.waitForSelector(".live");
}

async function navigation(page) {
  await page.click("#hot");
  assert.equal(await page.locator(".row").count(), 1);
  assert.match(page.url(), /#view=hot/);
  await page.click("#due");
  assert.match(await page.innerText("#tab-panel"), /leave recall/);
  await page.click("#queue");
  assert.equal(await page.locator(".row").count(), 1);
  assert.match(await page.innerText(".pending code"), /tendmem review .*rot-.* --format diff/);
  await checkLayout(page, "review");
  await page.click(".pending .copy");
  assert.equal(await page.evaluate(() => window.copiedText), await page.innerText(".pending code"));
  await page.click("#filters button:nth-child(2)");
  assert.equal(await page.locator(".row").count(), 2);
  await page.fill("#query","nimbrel");
  assert.equal(await page.locator(".row").count(), 1);
  await page.click("#tab-Related");
  assert.equal(await page.locator(".connection").count(), 2);
  await checkLayout(page, "connections");
  await page.locator(".connection").first().click();
  assert.equal(await page.locator(".row").count(), 3);
  assert.equal(await page.inputValue("#query"), "");
  assert.doesNotMatch(await page.innerText(".record-title"), /Nimbrel/);
  assert.doesNotMatch(page.url(), /nimbrel|corvane|quoddy/i);
  await page.goBack();
  await page.waitForSelector("#tab-Related[aria-selected=true]");
  assert.equal(await page.inputValue("#query"), "nimbrel");
  await page.click("#tab-Evidence");
  await page.click(".related");
  assert.equal(await page.innerText("#source-filter"), "ops/approvals.md");
  assert.equal(await page.locator(".row").count(), 3);
  for (const value of [page.url(),await page.evaluate(() => JSON.stringify(history.state))]) {
    assert.doesNotMatch(value, /nimbrel|approvals|ops/i);
  }
  await page.goBack();
  assert.equal(await page.inputValue("#query"), "nimbrel");
  assert.equal(await page.locator(".row").count(), 1);
  await page.goForward();
  assert.equal(await page.isVisible("#source-filter"), true);
  await page.click("#source-filter");
  await page.selectOption("#order","subject");
  await page.focus(".row[aria-current=true]");
  await page.keyboard.press("Home");
  await page.click("#next");
  assert.equal(await page.innerText("#position"), "2 of 3");
  await page.click("#prev");
  assert.equal(await page.innerText("#position"), "1 of 3");
  await page.click("#tab-Details");
  await page.click("#refresh");
  await page.waitForSelector("#refresh:enabled");
  assert.equal(await page.inputValue("#order"), "subject");
  assert.equal(await page.innerText("[role=tab][aria-selected=true]"), "Details");
  await page.reload();
  await page.waitForSelector("#tab-Details[aria-selected=true]");
  assert.equal(await page.inputValue("#order"), "subject");
  await page.click("#tab-Evidence");
  await page.selectOption("#order","attention");
}

async function revisions(page) {
  await page.route("**/api/history/*", route => route.fulfill({json:{
    notice:"Historical records only.",
    records:[{id:"past",banner:"HISTORICAL. Superseded.",claim:"Migration pending."},
             {id:"current",banner:"HISTORICAL. Current.",claim:"Migration approved."}]
  }}));
  await page.click("#tab-History");
  await page.click(".revision summary");
  await page.waitForSelector(".revision .live mark");
  assert.match(await page.innerText(".revision .span mark"), /pending/);
  assert.match(await page.innerText(".revision .live mark"), /approved/);
  await checkLayout(page, "history");
  await page.click("#tab-Evidence");
  await page.unroute("**/api/history/*");
}

async function mobile(page) {
  await page.click("#queue");
  await page.click(".row");
  assert.equal(await page.isVisible(".list"), false);
  assert.equal(await page.isVisible(".pending code"), true);
  await checkLayout(page, "mobile-review");
  await page.click("#back");
  await page.click("#filters button:nth-child(2)");
  await page.fill("#query","nimbrel");
  await page.click(".row");
  await page.click("#tab-History");
  await page.waitForSelector(".event");
  await page.click("#tab-Details");
  assert.match(await page.innerText("article"), /nimbrel-approval-approved/);
  await checkLayout(page, "mobile-details");
  await page.click("#tab-Related");
  await checkLayout(page, "mobile-connections");
  await page.locator(".connection").last().click();
  await page.goBack();
  await page.waitForSelector("#tab-Related[aria-selected=true]");
  assert.match(await page.innerText(".record-title"), /Nimbrel/);
  await page.goBack();
  assert.equal(await page.isVisible("#query"), true);
  assert.equal(await page.inputValue("#query"),"nimbrel");
  await page.fill("#query","missing entry");
  await page.getByText("Clear filters").click();
  assert.equal(await page.locator(".row").count(), 3);
  await page.click("#settings");
  await page.waitForSelector("#store-settings[open]");
  await page.keyboard.press("Escape");
  await page.click("#refresh");
  await page.waitForSelector("#refresh:enabled");
  assert.equal(await page.locator(".row").count(), 3);
}

async function largeStore(page) {
  await page.route("**/api/snapshot", async route => {
    const data = await (await route.fetch()).json();
    const first = data.records[0];
    data.records = Array.from({length:58},(_,i) => ({
      ...first, id:"memory-" + i, parents:i ? ["memory-0"] : [], entities:["Topic " + i], claim:"A <b>literal</b> tag in a claim.",
      sources:[{...first.sources[0], ref:"a".repeat(180) + ".md", current:""},
        {...first.sources[0],ref:"config.json",selector:"json_path",quote:"true",current:"true",
          reason:"same display text, different value type (now string)"}]
    }));
    await route.fulfill({json:data});
  });
  await page.click("#refresh");
  await page.waitForSelector("#result-pages");
  assert.equal(await page.locator(".row").count(), 50);
  await page.keyboard.press("/");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("End");
  assert.equal(await page.innerText("#position"), "58 of 58");
  assert.equal(await page.locator(".row").count(),8);
  await page.keyboard.press("Enter");
  assert.match(await page.innerText(".claim"), /<b>literal<\/b>/);
  assert.match(await page.innerText(".live"), /now empty/);
  assert.match(await page.locator(".live").last().innerText(), /different value type \(now string\)/);
  await checkLayout(page, "long-source");
  await page.click("#tab-Related");
  assert.match(await page.innerText(".relations"), /Derived from/);
  assert.equal(await page.locator(".connection").count(), 11);
  await page.click(".relations .more");
  assert.equal(await page.locator(".connection").count(), 21);
  await page.click("#tab-Evidence");
  await page.unroute("**/api/snapshot");
}

async function pagination(page) {
  await page.setViewportSize({width:1280,height:900});
  await page.route("**/api/snapshot", async route => {
    const data = await (await route.fetch()).json();
    const first = data.records[0];
    const number = n => String(n).padStart(5,"0");
    data.records = Array.from({length:10000}, (_,i) => ({
      ...first, id:"sample-" + number(i + 1), entities:["Topic " + (i + 1)],
      subject:"project/" + number(10000 - i), claim:"Sample reminder", sources:[],
      reviews:[], parents:[], assumptions:[], hot:false
    }));
    await route.fulfill({json:data});
  });
  const refresh = async () => {
    await page.click("#refresh");
    await page.waitForSelector("#refresh:enabled");
  };
  const position = async (n,focused = true) => {
    await page.waitForFunction(n => document.getElementById("position").textContent === n + " of 10000",n);
    const start = Math.floor((n-1)/50)*50 + 1;
    assert.equal(await page.innerText("#result-pages .range"),start + "–" + (start+49) + " of 10000");
    assert.equal(await page.locator("#results .row").count(),50);
    assert.equal(await page.locator("#results .row[tabindex='0'][aria-current=true]").count(),1);
    if (focused) assert.ok(await page.evaluate(() => document.activeElement.matches(".row[aria-current=true]")));
  };
  const next = page.locator("#result-pages button").last();
  const previous = page.locator("#result-pages button").first();
  await refresh();
  await position(1,false);
  assert.ok(await previous.isDisabled());
  await next.click();
  await position(51);
  await page.goBack();
  await position(1);
  await page.goForward();
  await position(51);
  for (const [key,n] of [["ArrowUp",50],["ArrowDown",51],["PageDown",101],["PageUp",51]]) {
    await page.keyboard.press(key);
    await position(n);
  }
  await previous.click();
  await position(1);
  await page.keyboard.press("End");
  await position(10000);
  assert.ok(await next.isDisabled());
  assert.equal(await page.innerText(".row[aria-current=true] .title"),"Topic 10000");
  await page.selectOption("#order","subject");
  await position(1,false);
  assert.equal(await page.innerText(".row[aria-current=true] .title"),"Topic 10000");
  await page.selectOption("#order","attention");
  await position(10000,false);
  await refresh();
  await position(10000,false);
  await page.fill("#query","sample-00003");
  assert.equal(await page.locator(".row").count(),1);
  assert.equal(await page.locator(".result-pages").count(),0);
  await page.keyboard.press("Escape");
  await position(3,false);
  await page.keyboard.press("ArrowUp");
  await position(10000);
  await page.keyboard.press("Home");
  await position(1);
  await page.keyboard.press("End");
  await position(10000);
  await page.reload();
  await position(1,false);
  await page.setViewportSize({width:320,height:850});
  await page.locator("#results .result-pages button").last().click();
  await position(51);
  await checkLayout(page,"paged-mobile");
  await page.click(".row[aria-current=true]");
  await page.click("#prev");
  assert.equal(await page.innerText("#position"),"50 of 10000");
  await page.click("#back");
  await position(50);
  await next.focus();
  await page.keyboard.press("Enter");
  await position(51);
  await previous.click();
  await position(1);
  await page.unroute("**/api/snapshot");
}

async function onboarding(page) {
  const handle = "20261212T123456Z-1abc23-cli";
  let names = [], omitted = 0, configured = false;
  await page.route("**/api/snapshot", async route => {
    const data = await (await route.fetch()).json();
    data.config.modules["subject-registry"] = true;
    data.config.subject_rules_approved = false;
    data.config.source_root_configured = configured;
    await route.fulfill({json:{...data,records:[],omitted,inbox:names}});
  });
  const refresh = async () => {
    await page.click("#refresh");
    await page.waitForSelector("#refresh:enabled");
  };
  await refresh();
  assert.equal(await page.isVisible("#query"),false);
  assert.equal(await page.innerText("#draft-count"),"0");
  assert.match(await page.innerText("#welcome"), /tendmem capture --help/);
  await page.click("#settings");
  assert.match(await page.innerText("#config"), /Needs approved rules/);
  await page.keyboard.press("Escape");
  await page.click("#inbox");
  assert.match(await page.innerText("#draft-list"), /No drafts/);
  await page.keyboard.press("Escape");
  await page.setViewportSize({width:1280,height:900});
  await checkLayout(page,"welcome");
  configured = true;
  await refresh();
  assert.match(await page.innerText("#welcome"), /tendmem suggest/);
  await page.setViewportSize({width:320,height:850});
  await page.click(".example summary");
  await page.click(".example .copy");
  assert.match(await page.evaluate(() => window.copiedText), /^tendmem capture .*--select /);
  await checkLayout(page,"welcome-mobile");
  omitted = 1;
  await refresh();
  assert.match(await page.innerText("#welcome"), /tendmem doctor/);
  names = [handle,"20261212T123456Z-1abc23-cli;echo","20261212T123456Z-1abc23-cli\n"];
  await refresh();
  assert.equal(await page.innerText("#draft-count"),"3");
  await page.focus("#welcome .primary");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#drafts[open]");
  assert.equal(await page.locator("#draft-list .copy").count(),1);
  assert.doesNotMatch(await page.innerText("#draft-list"), /;echo/);
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => window.copiedText),"tendmem inbox show " + handle);
  assert.equal(page.url().includes(handle),false);
  await checkLayout(page,"inbox-mobile");
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => document.activeElement.matches("#welcome .primary")),true);
  names = [handle];
  await refresh();
  await page.setViewportSize({width:1280,height:900});
  await page.click("#inbox");
  await checkLayout(page,"inbox");
  await page.keyboard.press("Escape");
  await page.unroute("**/api/snapshot");
  await refresh();
  assert.equal(await page.innerText("#draft-count"),"0");
  assert.equal(await page.isVisible("#welcome"),false);
  assert.equal(await page.isVisible("#query"),true);
}

async function test() {
  const server = spawn("tendmem", ["ui", "--demo"], {stdio:["ignore","pipe","inherit"]});
  let browser;
  try {
    const lines = createInterface({input:server.stdout});
    const {value} = await lines[Symbol.asyncIterator]().next();
    assert.match(value || "",/http:\/\/127\.0\.0\.1:\d+\//, "Could not start the demo");
    const url = value.match(/http:\/\/127\.0\.0\.1:\d+\//)[0];
    browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error));
    page.setDefaultTimeout(5000);
    // Keep all copy tests off the developer's clipboard, even after reload.
    await page.addInitScript(() => Object.defineProperty(navigator,"clipboard",{
      value:{writeText:async value => { window.copiedText = value; }}
    }));
    await page.goto(url);
    await page.waitForSelector(".live");
    assert.match(await page.innerText(".live"), /Approved/);
    assert.match(await page.innerText(".span"), /Pending/);
    assert.match(await page.innerText(".live mark"), /Approved/);
    assert.match(await page.innerText(".span mark"), /Pending/);
    await keyboard(page);
    await navigation(page);
    await revisions(page);
    for (const width of [1440, 1024, 820, 768, 390, 320]) {
      await page.setViewportSize({width, height:950});
      await checkLayout(page, width);
    }
    await mobile(page);
    // Exercise the same lifecycle callbacks on Chromium builds where
    // the back-forward cache is disabled during automation.
    await page.fill("#query","corvane");
    await page.evaluate(() => dispatchEvent(new PageTransitionEvent("pagehide",{persisted:true})));
    assert.equal(await page.inputValue("#query"), "");
    assert.equal(await page.textContent("#content"), "");
    assert.equal(await page.locator(".row").count(), 0);
    await page.evaluate(() => dispatchEvent(new PageTransitionEvent("pageshow",{persisted:true})));
    await page.waitForSelector(".row");
    assert.equal(await page.locator(".row").count(), 3);
    await largeStore(page);
    await pagination(page);
    await onboarding(page);
    await page.route("**/api/snapshot", route => route.fulfill({status:500}));
    await page.click("#refresh");
    await page.waitForSelector("#error");
    assert.equal(await page.isVisible("#workspace"), false);
    await page.unroute("**/api/snapshot");
    await page.click("#refresh");
    await page.waitForSelector(".row");
    assert.deepEqual(errors, []);
  } finally {
    server.kill("SIGINT");
    if (browser) await browser.close();
  }
}
test().catch(error => {console.error(error); process.exitCode = 1;});
