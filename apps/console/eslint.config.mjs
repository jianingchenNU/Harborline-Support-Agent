import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";
import { defineConfig, globalIgnores } from "eslint/config";

// Buyer text is untrusted: it is rendered as text nodes only, never as HTML.
const message = "dangerouslySetInnerHTML is forbidden: render untrusted text as text nodes.";

export default defineConfig([
  ...nextCoreWebVitals,
  ...nextTypescript,
  {
    // Inline comments cannot switch a rule off (they are reported as warnings instead).
    linterOptions: { noInlineConfig: true },
    rules: {
      // Wider than react/no-danger, which sees JSX attributes only: also object properties
      // (createElement, spread props) and assignments.
      "no-restricted-syntax": [
        "error",
        { selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']", message },
        { selector: "Property[key.name='dangerouslySetInnerHTML']", message },
        { selector: "Property[key.value='dangerouslySetInnerHTML']", message },
        { selector: "MemberExpression[property.name='dangerouslySetInnerHTML']", message },
        { selector: "MemberExpression[property.value='dangerouslySetInnerHTML']", message },
      ],
    },
  },
  globalIgnores([".next/**", ".npm-cache/**", "next-env.d.ts"]),
]);
