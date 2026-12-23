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

/** "GBP 1,234.56" from integer minor units; digits are moved as text, never divided. */
export function formatMoney({ amount_minor, currency }: Money): string {
  if (!Number.isSafeInteger(amount_minor)) return "Amount not readable";
  const sign = amount_minor < 0 ? "-" : "";
  const digits = String(Math.abs(amount_minor));
  const decimals = Object.hasOwn(DECIMALS, currency) ? DECIMALS[currency] : undefined;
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
