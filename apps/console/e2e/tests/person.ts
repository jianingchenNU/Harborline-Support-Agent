import {
  type Browser,
  type BrowserContext,
  expect,
  type Locator,
  type Page,
} from "@playwright/test";

export const CONSOLE = required("E2E_CONSOLE_URL");
const COOKIE = "__Host-hl_session";

export function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set: use make console-e2e`);
  return value;
}

/** Every token and cookie value of this run. Only ever compared, never printed. */
export const secrets = { token: new Set<string>(), cookie: new Set<string>() };

interface Expected {
  status: number;
  path: RegExp;
}

/** One person with a browser of their own, and everything that must not happen in it. */
export class Person {
  /** Refusals the browser may log now; everything else in its console is a fault. */
  expected: Expected[] = [];
  readonly faults: string[] = [];
  readonly posts: string[] = [];
  apiAnswers = 0;

  private constructor(
    readonly name: string,
    readonly context: BrowserContext,
    readonly page: Page,
  ) {}

  static async arrive(browser: Browser, name: string): Promise<Person> {
    const context = await browser.newContext({
      baseURL: CONSOLE,
      viewport: { width: 1280, height: 1000 },
      colorScheme: "light",
      locale: "en-GB",
      timezoneId: "UTC",
    });
    const person = new Person(name, context, await context.newPage());
    person.watch();
    return person;
  }

  private watch(): void {
    this.context.on("console", (message) => {
      if (!["error", "warning"].includes(message.type())) return;
      const text = message.text();
      const path = pathOf(message.location().url);
      const known = this.expected.some(
        (one) =>
          text.includes(`the server responded with a status of ${one.status} `) &&
          one.path.test(path),
      );
      if (!known) this.faults.push(`${message.type()} at ${path}: ${text}`);
    });
    this.context.on("weberror", (error) =>
      this.faults.push(`page error: ${error.error().message}`),
    );
    this.context.on("request", (request) => {
      const url = request.url();
      if (new URL(url).origin !== CONSOLE) this.faults.push(`request to ${new URL(url).origin}`);
      if (holds(url, "token") || holds(url, "cookie")) this.faults.push("a secret in an address");
      if (request.method() === "POST") this.posts.push(pathOf(url));
    });
    this.context.on("response", (response) => {
      const path = pathOf(response.url());
      const headers = response.headers();
      if (headers["x-content-type-options"] !== "nosniff") this.faults.push(`no nosniff: ${path}`);
      if (!path.startsWith("/v1/")) return;
      this.apiAnswers += 1;
      if (headers["cache-control"] !== "no-store") this.faults.push(`may be cached: ${path}`);
    });
  }

  /** Types the token of this person into the form; an error never repeats what was typed. */
  async signIn(page = this.page): Promise<void> {
    const token = required(`HARBORLINE_E2E_${this.name.toUpperCase()}`);
    secrets.token.add(token);
    try {
      await page.getByLabel("Personal access token").fill(token);
    } catch {
      throw new Error("the token could not be typed into the sign-in form");
    }
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    await expect(page.getByText(`${this.name} (`)).toBeVisible();
    secrets.cookie.add((await this.sessionCookie()).value);
  }

  async sessionCookie() {
    const cookie = (await this.context.cookies(CONSOLE)).find(({ name }) => name === COOKIE);
    if (cookie === undefined) throw new Error("the browser did not keep the session cookie");
    return cookie;
  }
}

/** Whether `text` holds a secret of this run. The answer is a word, so nothing can be printed. */
export function holds(text: string, kind: keyof typeof secrets): boolean {
  return [...secrets[kind]].some((secret) => text.includes(secret));
}

export function pathOf(url: string): string {
  return URL.canParse(url) ? new URL(url).pathname : url;
}

/** Presses Tab until `target` has the focus, as a person without a mouse does. */
export async function tabTo(page: Page, target: Locator): Promise<void> {
  await expect(target).toBeVisible();
  for (let presses = 0; presses < 80; presses += 1) {
    if (await target.evaluate((element) => element === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error("Tab does not reach the control");
}
