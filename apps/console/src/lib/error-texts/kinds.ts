/** Per error code: a sentence, or a function of the error's extra keys (`reason`, `status`). */
export type ErrorTexts = Readonly<
  Record<string, string | ((details: Readonly<Record<string, unknown>>) => string)>
>;
