import { render } from "@testing-library/react";
import { expect, test } from "vitest";

import { UntrustedText } from "@/components/untrusted-text";
import { splitHidden } from "@/lib/untrusted";

const shown = (text: string) =>
  splitHidden(text)
    .map((part) => (part.kind === "text" ? part.text : `[${part.codes.join(" ")}]`))
    .join("");

test("markup, links and images stay text", () => {
  const text =
    '<img src=x onerror=alert(1)> <a href="javascript:alert(1)">pay</a> https://evil.example ![x](y)';
  const { container } = render(<UntrustedText text={text} block />);
  expect(container).toHaveTextContent(text);
  expect(container.querySelectorAll("img, a, script")).toHaveLength(0);
  expect(container.firstElementChild?.childNodes).toHaveLength(1);
  expect(container.firstElementChild?.firstChild?.nodeType).toBe(Node.TEXT_NODE);
});

test.each([
  ["direction override", "invoice\u202Efdp.exe", "invoice[U+202E]fdp.exe"],
  ["direction isolate", "a\u2066b\u2069", "a[U+2066]b[U+2069]"],
  ["zero-width space and joiner", "pay\u200Bpal\u200D!", "pay[U+200B]pal[U+200D]!"],
  ["byte order mark, soft hyphen", "\uFEFFa\u00ADb", "[U+FEFF]a[U+00AD]b"],
  ["tag characters", "ok\u{E0049}\u{E0047}", "ok[U+E0049 U+E0047]"],
  ["loose variation selectors", "a\uFE0Fb\u{E0101}", "a[U+FE0F]b[U+E0101]"],
  ["controls", "a\u0000b\u001Bc\u007F", "a[U+0000]b[U+001B]c[U+007F]"],
  ["a lone carriage return", "real\rfake", "real[U+000D]fake"],
  ["line and paragraph separators", "a\u2028b\u2029", "a[U+2028]b[U+2029]"],
  ["blanks that are letters", "a\u3164b\u2800", "a[U+3164]b[U+2800]"],
  ["a lone surrogate", "a\uD800b", "a[U+D800]b"],
])("made visible: %s", (_name, text, expected) => {
  expect(shown(text)).toBe(expected);
});

test.each([
  ["line breaks and tabs", "a\r\n\tb\nc", "a\n\tb\nc"],
  ["accents, Arabic, Chinese", "Müller مرحبا 你好", "Müller مرحبا 你好"],
  ["emoji sequences", "👨‍👩‍👧 ❤️ 1️⃣ 🏴󠁧󠁢󠁥󠁮󠁧󠁿", "👨‍👩‍👧 ❤️ 1️⃣ 🏴󠁧󠁢󠁥󠁮󠁧󠁿"],
  ["nothing", "", ""],
])("left as it is: %s", (_name, text, expected) => {
  expect(shown(text)).toBe(expected);
});

test("a long run is counted, and the text around it cannot be reordered", () => {
  const { container } = render(<UntrustedText text={`a${"\u200B".repeat(500)}`} />);
  expect(container).toHaveTextContent("ahidden: U+200B U+200B U+200B and 497 more");
  expect(container.firstElementChild).toHaveAttribute("dir", "auto");
  expect(container.firstElementChild?.tagName).toBe("BDI");
});
