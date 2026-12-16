await page.goto("http://127.0.0.1:4173/", {waitUntil: "domcontentloaded"});
await page.waitForTimeout(1200);
const shot1 = await page.screenshot({fullPage: false});
// login as user01
const u = page.locator("input").first();
const inputs = page.locator("input");
const n = await inputs.count();
const info = [];
for (let i = 0; i < n; i++) {
  info.push(await inputs.nth(i).evaluate(el => el.type + "/" + (el.placeholder || "")));
}
await inputs.nth(0).fill("user01");
await inputs.nth(1).fill("123456");
const btn = page.locator("button").filter({hasText: /登录|进入/}).first();
await btn.click();
await page.waitForTimeout(2500);
const url2 = page.url();
const shot2 = await page.screenshot({fullPage: false});
return {inputs: info, afterLoginUrl: url2, shotLogin: shot1, shotAfter: shot2};
