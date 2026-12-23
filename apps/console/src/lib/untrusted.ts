export type TextPart = { kind: "text"; text: string } | { kind: "hidden"; codes: string[] };

// Built from strings: the "v" flag is newer than the compile target, not than the browsers.
// Real emoji sequences may hold a joiner or a variation selector; those stay readable.
const EMOJI = new RegExp("^\\p{RGI_Emoji}$", "v");
const PARTS = new RegExp(
  // 1: an emoji sequence. 2: control, format, bidi, unassigned-looking blanks, line separators,
  // lone surrogates. Tab and line feed are ordinary; U+2800 and U+3164 look like a space.
  "(\\p{RGI_Emoji})|([[\\p{Cc}--[\\t\\n]]\\p{Cf}\\p{Bidi_Control}\\p{Default_Ignorable_Code_Point}\\p{Zl}\\p{Zp}\\p{Cs}\\u2800]+)",
  "gv",
);

/** Splits text from outside into what can be seen and runs of characters that cannot. */
export function splitHidden(raw: string): TextPart[] {
  const text = raw.replaceAll("\r\n", "\n");
  const parts: TextPart[] = [];
  let end = 0;
  for (const match of text.matchAll(PARTS)) {
    if (EMOJI.test(match[0])) continue;
    if (match.index > end) parts.push({ kind: "text", text: text.slice(end, match.index) });
    parts.push({ kind: "hidden", codes: Array.from(match[0], codeName) });
    end = match.index + match[0].length;
  }
  if (end < text.length) parts.push({ kind: "text", text: text.slice(end) });
  return parts;
}

function codeName(character: string): string {
  return `U+${(character.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}`;
}
