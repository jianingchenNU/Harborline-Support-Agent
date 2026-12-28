import type { Money } from "@/api/types";

// The same table as packages/common/src/common/money.py: a currency outside it has no known
// number of decimals, so its amount is shown in minor units instead of a guess.
const DECIMALS: Readonly<Record<string, number>> = {
  ...Object.fromEntries(
    (
      "USD EUR GBP AUD CAD CHF CNY HKD SGD NZD SEK NOK DKK PLN CZK HUF MXN BRL ZAR INR AED SAR " +
      "TRY ILS THB MYR"
    )
      .split(" ")
      .map((code) => [code, 2]),
  ),
  ...Object.fromEntries("JPY KRW CLP VND ISK".split(" ").map((code) => [code, 0])),
  ...Object.fromEntries("KWD BHD OMR JOD TND".split(" ").map((code) => [code, 3])),
};

/** How many decimals the amounts of a currency have; undefined for one outside the table. */
export function decimalsOf(currency: string): number | undefined {
  return Object.hasOwn(DECIMALS, currency) ? DECIMALS[currency] : undefined;
}

/** "GBP 1,234.56" from integer minor units; digits are moved as text, never divided. */
export function formatMoney({ amount_minor, currency }: Money): string {
  if (!Number.isSafeInteger(amount_minor)) return "Amount not readable";
  const sign = amount_minor < 0 ? "-" : "";
  const digits = String(Math.abs(amount_minor));
  const decimals = decimalsOf(currency);
  if (decimals === undefined) return `${sign}${group(digits)} minor units of ${currency}`;
  const padded = digits.padStart(decimals + 1, "0");
  const whole = padded.slice(0, padded.length - decimals);
  const fraction = decimals > 0 ? `.${padded.slice(-decimals)}` : "";
  return `${currency} ${sign}${group(whole)}${fraction}`;
}

function group(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+$)/g, ",");
}

const TIME = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** "08 Dec 2026, 10:42 UTC": the stored time zone, the same for every reader. */
export function formatTime(iso: string): string {
  const time = new Date(iso);
  // Without a zone the browser would read it as local time.
  if (!/(?:Z|[+-]\d{2}:?\d{2})$/.test(iso) || Number.isNaN(time.getTime())) {
    return "Time not readable";
  }
  return `${TIME.format(time)} UTC`;
}

/** How long ago, measured at `now` (milliseconds); null when it cannot be told. */
export function formatAge(iso: string, now: number): string | null {
  const minutes = Math.floor((now - Date.parse(iso)) / 60_000);
  if (!(minutes >= 0)) return null; // not readable, or a clock that is ahead of this one
  if (minutes < 1) return "less than a minute";
  if (minutes < 60) return count(minutes, "minute");
  if (minutes < 48 * 60) return count(Math.floor(minutes / 60), "hour");
  return count(Math.floor(minutes / (24 * 60)), "day");
}

export function formatSize(bytes: number): string {
  if (bytes < 1000) return count(bytes, "byte");
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} kB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

export function count(n: number, unit: string): string {
  return `${n} ${unit}${n === 1 ? "" : "s"}`;
}

const CODE = /^[a-z]+(?:[_:][a-z]+)+$/; // no digits: a reference stays as it was written

/** A text that may be a code: "claim_window:open" → "Claim window: open"; other text stays. */
export function plainWords(text: string): string {
  return CODE.test(text) ? codeWords(text.replaceAll(":", ": ")) : text;
}

const LANGUAGE_NAMES = new Intl.DisplayNames("en", { type: "language" });

/** "de" → "German"; what is no language code stays as sent. */
export function languageName(code: string): string {
  try {
    return LANGUAGE_NAMES.of(code) ?? code;
  } catch {
    return code;
  }
}

/** "issue_credit_note" → "Issue credit note". */
export function codeWords(code: string): string {
  const words = code.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
