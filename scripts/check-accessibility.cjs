// Run against a local static preview; see README.md for pinned audit dependencies.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const axePath = require.resolve("axe-core/axe.min.js");

async function check() {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || "chromium" });
  try {
    for (const colorScheme of ["light", "dark"]) {
      for (const width of [1280, 320]) {
        const page = await browser.newPage({ colorScheme, viewport: { width, height: 900 } });
        try {
          const response = await page.goto(process.argv[2] || "http://127.0.0.1:8000");
          assert.equal(response.status(), 200);
          const stylesheet = page.locator('link[href="assets/primer.css"]');
          assert.equal(await stylesheet.evaluate(link => Boolean(link.sheet?.cssRules.length)), true,
            "Stage assets/primer.css before auditing");
          await page.addScriptTag({ path: axePath });
          const result = await page.evaluate(async () => {
            const { violations, incomplete } = await axe.run(document, {
              runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] }
            });
            return {
              violations: violations.map(({ id, nodes }) => ({ id, targets: nodes.map(node => node.target) })),
              incomplete: incomplete.map(({ id, nodes }) => ({ id, count: nodes.length }))
            };
          });
          console.log(JSON.stringify({ colorScheme, width, ...result }));
          assert.deepEqual(result.violations, [], "axe violations");
          assert.equal(await page.locator("body").evaluate(body =>
            getComputedStyle(body).backgroundColor), colorScheme === "dark" ? "rgb(13, 17, 23)" : "rgb(255, 255, 255)");
          const assertNoOverflow = async () => assert.equal(await page.evaluate(() =>
            document.documentElement.scrollWidth <= window.innerWidth), true, "Horizontal overflow");
          await assertNoOverflow();

          await page.keyboard.press("Tab");
          assert.equal(await page.locator(".skip-link").evaluate(link => {
            const bounds = link.getBoundingClientRect();
            return document.activeElement === link && bounds.top >= 0 && bounds.right <= innerWidth;
          }), true, "Skip link must be visible on first Tab");
          await page.keyboard.press("Enter");
          await page.waitForFunction(() => document.activeElement.id === "main");
          assert.equal(await page.locator("#main").evaluate(main =>
            getComputedStyle(main).outlineStyle), "solid");
          await page.keyboard.press("Tab");
          const target = await page.evaluate(() => document.activeElement.getAttribute("href"));
          assert.match(target, /^#/);
          await page.keyboard.press("Enter");
          await page.waitForFunction(id => document.activeElement.id === id, target.slice(1));
          await page.keyboard.press("Tab");
          assert.equal(await page.evaluate(() =>
            document.activeElement.matches(".project-card h3 a")), true, "Topic navigation must move keyboard focus to its projects");

          await page.emulateMedia({ reducedMotion: "reduce" });
          assert.equal(await page.evaluate(() =>
            getComputedStyle(document.documentElement).scrollBehavior), "auto");
          await page.addStyleTag({ content: `
            * { line-height: 1.5 !important; letter-spacing: .12em !important; word-spacing: .16em !important; }
            p { margin-bottom: 2em !important; }
          ` });
          await assertNoOverflow();
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
}

check().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
