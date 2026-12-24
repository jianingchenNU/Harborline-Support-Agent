import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";
import { defineConfig, globalIgnores } from "eslint/config";

const storage = "Nothing is stored in the browser: no token, no session, no data.";
const server = "The console server reads no cookie and no header and has no server function.";

// Buyer text is untrusted: it is rendered as text nodes only, never as HTML.
const message = "dangerouslySetInnerHTML is forbidden: render untrusted text as text nodes.";

const html = [
  // Wider than react/no-danger, which sees JSX attributes only: also object properties
  // (createElement, spread props) and assignments.
  { selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']", message },
  { selector: "Property[key.name='dangerouslySetInnerHTML']", message },
  { selector: "Property[key.value='dangerouslySetInnerHTML']", message },
  { selector: "MemberExpression[property.name='dangerouslySetInnerHTML']", message },
  { selector: "MemberExpression[property.value='dangerouslySetInnerHTML']", message },
];
const storageGlobals = ["localStorage", "sessionStorage", "indexedDB"].map((name) => ({
  name,
  message: storage,
}));

export default defineConfig([
  ...nextCoreWebVitals,
  ...nextTypescript,
  {
    // Inline comments cannot switch a rule off (they are reported as warnings instead).
    linterOptions: { noInlineConfig: true },
    rules: {
      "no-restricted-syntax": ["error", ...html],
      // A photo is served by the API to the signed-in browser. next/image would fetch it on the
      // console's server, which has no session.
      "@next/next/no-img-element": "off",
    },
  },
  {
    // The code of the console itself; tests may look into the storage they check.
    files: ["src/**"],
    rules: {
      "no-restricted-syntax": [
        "error",
        ...html,
        {
          selector: "MemberExpression[property.name=/^(innerHTML|outerHTML|insertAdjacentHTML)$/]",
          message: "Render text as text nodes, never as HTML.",
        },
        {
          selector: "MemberExpression[property.name=/^(localStorage|sessionStorage|indexedDB)$/]",
          message: storage,
        },
        { selector: "MemberExpression[property.name=/^cookies?$/]", message: storage },
        { selector: "ExpressionStatement[directive='use server']", message: server },
      ],
      "no-restricted-globals": [
        "error",
        ...storageGlobals,
        { name: "fetch", message: "Use api() from src/api/client.ts." },
      ],
      "no-restricted-imports": ["error", { name: "next/headers", message: server }],
      "no-console": "error",
    },
  },
  {
    // The one place that talks to the API.
    files: ["src/api/client.ts"],
    rules: { "no-restricted-globals": ["error", ...storageGlobals] },
  },
  globalIgnores([".next/**", ".npm-cache/**", "next-env.d.ts"]),
]);
