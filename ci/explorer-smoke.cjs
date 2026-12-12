// Optional end-to-end check. Requires tendmem on PATH and Playwright with Chromium.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const assert = require("node:assert/strict");

async function test() {
  const server = spawn("tendmem", ["ui", "--demo"], {stdio:["ignore","pipe","inherit"]});
  let browser;
  try {
    const lines = createInterface({input:server.stdout});
    const {value} = await lines[Symbol.asyncIterator]().next();
    const url = value.match(/http:\/\/127\.0\.0\.1:\d+\//)[0];
    browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error));
    page.setDefaultTimeout(5000);
    await page.goto(url);
    await page.waitForSelector(".live");
    assert.match(await page.innerText(".live"), /Approved/);
    assert.match(await page.innerText(".span"), /Pending/);
    assert.match(await page.innerText(".live mark"), /Approved/);
    assert.match(await page.innerText(".span mark"), /Pending/);
    await page.keyboard.press("/");
    assert.equal(await page.evaluate(() => document.activeElement.id), "query");
    for (const width of [1440, 1024, 820, 768, 390, 320]) {
      await page.setViewportSize({width, height:950});
      assert(await page.evaluate(() => document.body.scrollWidth <= innerWidth), "Overflow at " + width);
      await page.locator("#query").blur();
      if (process.env.SCREENSHOTS) await page.screenshot({path:process.env.SCREENSHOTS + "/" + width + ".png",fullPage:true});
    }
    await page.click("#queue");
    assert.equal(await page.locator(".row").count(), 1);
    assert.match(await page.innerText(".pending code"), /tendmem review .*rot-.* --format diff/);
    await page.click("#queue");
    await page.click("#filters button:nth-child(2)");
    assert.equal(await page.locator(".row").count(), 2);
    await page.fill("#query","nimbrel");
    assert.equal(await page.locator(".row").count(), 1);
    await page.click(".row");
    await page.getByText("History",{exact:true}).click();
    await page.waitForSelector(".event");
    await page.getByText("Details",{exact:true}).click();
    assert.match(await page.innerText("article"), /nimbrel-approval-approved/);
    await page.fill("#query","missing entry");
    await page.getByText("Clear filters").click();
    assert.equal(await page.locator(".row").count(), 3);
    await page.click("#settings");
    await page.waitForSelector("dialog[open]");
    await page.keyboard.press("Escape");
    await page.click("#refresh");
    await page.waitForSelector("#refresh:enabled");
    assert.equal(await page.locator(".row").count(), 3);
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
