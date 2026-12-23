import { expect, test } from "vitest";

import { decimalsOf, editableAmounts, parseAmount } from "@/lib/approval-amount";
import { formatMoney } from "@/lib/format";

import { creditNote, request } from "./fixtures";

const money = (amount_minor: number, currency = "EUR") => ({ amount_minor, currency });
const limits = (max: number, currency = "EUR", now = max) => ({
  current: money(now, currency),
  proposed: money(max, currency),
});

test.each([
  ["900.00", "EUR", 90000],
  ["900", "EUR", 90000],
  ["900.5", "EUR", 90050],
  [" 0.01 ", "EUR", 1],
  ["0.29", "EUR", 29], // 0.29 * 100 is 28.999999999999996 as a float
  ["1.15", "EUR", 115], // 1.15 * 100 is 114.99999999999999
  ["900", "JPY", 900],
  ["1.234", "KWD", 1234],
])("%s in %s is %d minor units, exactly", (typed, currency, minor) => {
  expect(parseAmount(typed, limits(115000, currency))).toEqual({ amount: money(minor, currency) });
});

test("every amount that is shown can be typed and gives the same minor units", () => {
  for (const currency of ["EUR", "JPY", "KWD"]) {
    for (let minor = 1; minor < 3000; minor += 7) {
      const typed = formatMoney(money(minor, currency)).replace(`${currency} `, "");
      expect(parseAmount(typed.replaceAll(",", ""), limits(999999, currency))).toEqual({
        amount: money(minor, currency),
      });
    }
  }
});

test("the largest amounts keep every digit", () => {
  const max = Number.MAX_SAFE_INTEGER; // 9007199254740991
  expect(parseAmount("90071992547409.90", limits(max))).toEqual({ amount: money(max - 1) });
  expect(parseAmount("90071992547409.92", limits(max))).toHaveProperty("problem");
});

test.each([
  ["", "Enter an amount."],
  ["1,150.00", "digits only"],
  ["1,15", "digits only"],
  ["1 150", "digits only"],
  ["-5", "digits only"],
  ["+5", "digits only"],
  ["1e2", "digits only"],
  ["0x10", "digits only"],
  [".5", "digits only"],
  ["5.", "digits only"],
  ["٩٠٠", "digits only"],
  ["EUR 900", "digits only"],
  ["1.150", "at most 2 decimals"], // a German reader means 1150
  ["0", "more than zero"],
  ["0.00", "more than zero"],
  ["1150.01", "at most EUR 1,150.00, as proposed"],
  ["99999999999999999999999", "at most EUR 1,150.00"],
  ["1150.00", "already EUR 1,150.00"],
])("%j is refused before anything is sent", (typed, text) => {
  expect(parseAmount(typed, limits(115000))).toEqual({ problem: expect.stringContaining(text) });
});

test("after an earlier edit the limit is still the proposed amount", () => {
  const after = limits(115000, "EUR", 90000);
  expect(parseAmount("1000", after)).toEqual({ amount: money(100000) });
  expect(parseAmount("1150", after)).toEqual({ amount: money(115000) });
  expect(parseAmount("900", after)).toHaveProperty("problem");
});

test("a currency without known decimals cannot be edited", () => {
  expect([decimalsOf("EUR"), decimalsOf("JPY"), decimalsOf("KWD"), decimalsOf("XTS")]).toEqual([
    2,
    0,
    3,
    undefined,
  ]);
  expect(parseAmount("5", limits(1000, "XTS"))).toHaveProperty("problem");
});

test("only a money action with a verdict and one readable currency can be edited", () => {
  const editable = (over: Parameters<typeof request>[0]) => editableAmounts(request(over)).length;
  expect(editable({})).toBe(1);
  expect(editable({ verdicts: [null] })).toBe(0);
  expect(editable({ proposed_actions: [] })).toBe(0);
  expect(editable({ proposed_actions: [creditNote(115000, "USD")] })).toBe(0);
  expect(editable({ actions: [creditNote(2 ** 53)] })).toBe(0);
  const cancel = { ...creditNote(1), action_type: "cancel_order" as const, payload: {} };
  expect(editable({ actions: [cancel], proposed_actions: [cancel] })).toBe(0);
});
