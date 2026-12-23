// @vitest-environment node
import { ESLint } from "eslint";
import { expect, test } from "vitest";

// The project's own eslint.config.mjs, applied to source text as if it were a file in src/.
const eslint = new ESLint({ cwd: process.cwd() });

async function errors(code: string): Promise<string[]> {
  const [result] = await eslint.lintText(code, { filePath: "src/app/example.tsx" });
  return (result?.messages ?? []).filter((m) => m.severity === 2).map((m) => m.message);
}

const attribute = `export const A = ({ t }: { t: string }) => (
  <p dangerouslySetInnerHTML={{ __html: t }} />
);`;

test.each([
  ["a JSX attribute", attribute],
  [
    "a JSX attribute on a component",
    `import { P } from "./p";
export const A = ({ t }: { t: string }) => <P dangerouslySetInnerHTML={{ __html: t }} />;`,
  ],
  [
    "spread props",
    `export const A = ({ t }: { t: string }) => {
  const props = { dangerouslySetInnerHTML: { __html: t } };
  return <p {...props} />;
};`,
  ],
  [
    "a quoted key",
    `export const props = (t: string) => ({ "dangerouslySetInnerHTML": { __html: t } });`,
  ],
  [
    "an assignment",
    `export const set = (props: Record<string, unknown>, t: string) => {
  props.dangerouslySetInnerHTML = { __html: t };
};`,
  ],
  ["a disable comment", `/* eslint-disable */\n${attribute}`],
])("lint rejects dangerouslySetInnerHTML: %s", async (_name, code) => {
  expect(await errors(code)).toEqual([
    expect.stringContaining("dangerouslySetInnerHTML is forbidden"),
  ]);
});

test("lint accepts the same text rendered as a text node", async () => {
  expect(await errors(`export const A = ({ t }: { t: string }) => <p>{t}</p>;`)).toEqual([]);
});
