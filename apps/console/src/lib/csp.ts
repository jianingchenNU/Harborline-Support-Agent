/** The content security policy of every page. Scripts and styles run only with the nonce. */
export function contentSecurityPolicy(nonce: string, development = false): string {
  // React needs eval for its error stacks in development only.
  const evalInDevelopment = development ? " 'unsafe-eval'" : "";
  return [
    "default-src 'none'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${evalInDevelopment}`,
    `style-src 'self' 'nonce-${nonce}'`,
    "img-src 'self'",
    "font-src 'self'",
    "connect-src 'self'",
    "base-uri 'none'",
    // Forms are sent by script (fetch); a native submission would leave the page.
    "form-action 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}
