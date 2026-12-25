// The damage claim in the public demo, as pictures for docs/img/damage-claim.gif (scripts/demo_gif.sh).
// It is also a check: every step waits for what the page must say, and a refusal must be a refusal.
import { mkdirSync, writeFileSync } from "node:fs";

import { chromium } from "@playwright/test";

const URL_ = process.env.E2E_CONSOLE_URL;
const OUT = "/out";
const DAMAGE = "HL-#100002"; // the second of the four mails
const LONG = { timeout: 90_000 }; // the agent works between two steps

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1000, height: 640 } });
page.setDefaultTimeout(20_000);
const scenes = [];

async function scene(seconds, caption, target) {
  if (target) await target.evaluate((node) => node.scrollIntoView({ block: "center" }));
  const file = `${String(scenes.length).padStart(2, "0")}.png`;
  await page.screenshot({ path: `${OUT}/${file}` });
  scenes.push({ file, seconds, caption });
}
const button = (name) => page.getByRole("button", { name, exact: true });
const main = (name) =>
  page.getByRole("navigation", { name: "Main" }).getByRole("link", { name }).click();

/** Opens the damage claim's approval as soon as the agent has asked for it. */
async function openApproval() {
  await main("Approvals");
  const link = page.getByRole("row").filter({ hasText: DAMAGE }).getByRole("link").first();
  await link.waitFor(LONG);
  await link.click();
  await button("Approve…").waitFor(LONG);
}
async function approve() {
  await button("Approve…").click();
  const panel = page.getByRole("group", { name: "Approve this?" });
  await panel.waitFor();
  return panel;
}

async function mustBeOff(name) {
  if (!(await button(name).isDisabled())) throw new Error(`${name} is not switched off`);
}

mkdirSync(OUT, { recursive: true });
await page.goto(`${URL_}/`);
await button("Continue as Sam (supervisor)").waitFor();
await scene(3, "One click signs you in as the supervisor");
await button("Continue as Sam (supervisor)").click();

await main("Tickets");
await page.getByRole("link", { name: "All", exact: true }).click();
await page.getByRole("row").filter({ hasText: DAMAGE }).waitFor();
await scene(3, "Four buyers have written. The agent has read their mails");

await openApproval();
await scene(3.5, "Damaged goods: the agent asks before it acts");
await scene(
  3.5,
  "Rules in code decided, not the model",
  page.getByRole("group", { name: "Policy verdict" }),
);

const photo = page.getByRole("img", { name: "Photo from the message" });
await photo.waitFor();
await scene(3.5, "The buyer's photo, described by a model", photo);

await mustBeOff("Reject…");
const id = page.url().split("/").pop();
const refused = await page.evaluate(async (approval) => {
  const answer = await fetch(`/v1/approvals/${approval}/decision`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Harborline-Console": "1" },
    body: JSON.stringify({ decision: "reject", revision: 1, comment: "no" }),
  });
  return `${answer.status} ${await answer.text()}`;
}, id);
console.log("reject on the server:", refused);
if (!refused.startsWith("403") || !refused.includes("not_in_public_demo")) throw new Error(refused);

let panel = await approve();
await scene(3, "First approval: register the claim. No money moves yet", panel);
await button("Yes, approve").click();
await page.getByText("Approved. No key is missing.").waitFor();

await page.waitForTimeout(6000);
await openApproval();
await mustBeOff("Reject…");
await mustBeOff("Change the amount…");
panel = await approve();
await scene(3.5, "Second approval: the credit note", panel);
await button("Yes, approve").click();
await page.getByText("Approved. No key is missing.").waitFor();
await scene(2, "Approved. The agent carries it out and writes a reply");

await main("Tickets");
await page.getByRole("link", { name: "Review", exact: true }).click();
const ticket = page.getByRole("row").filter({ hasText: DAMAGE }).getByRole("link").first();
await ticket.waitFor(LONG);
await ticket.click();
await button("Release…").first().waitFor(LONG);
await scene(4, "The reply about money waits for a person", button("Release…").first());
await button("Release…").first().click();
await button("Yes, release and send").waitFor();
await scene(3, "You can change the text, then release it", button("Yes, release and send"));
await button("Yes, release and send").click();
const sent = page.getByText("Sent", { exact: true }).first();
await sent.waitFor(LONG);
await scene(3, "Sent, to a test mailbox. The ticket is resolved", sent);
await page.getByRole("link", { name: "Audit trail" }).click();
await page.waitForURL(/\/audit$/);
await page.getByText("Loading").waitFor({ state: "hidden" });
const decision = page.getByRole("listitem").filter({ hasText: "Sam" }).first();
await decision.waitFor();
await scene(3, "Every step and every decision is in the audit trail", decision);

writeFileSync(`${OUT}/scenes.json`, JSON.stringify(scenes));
await browser.close();
console.log(`tour: ${scenes.length} pictures`);
