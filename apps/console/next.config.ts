import type { NextConfig } from "next";

const root = import.meta.dirname;

/**
 * Where /v1 is forwarded to. Read at build time only: Next.js writes the target into the build
 * (Dockerfile: build argument CONSOLE_API_ORIGIN). The default is the compose service.
 */
function apiOrigin(): string {
  const value = process.env.CONSOLE_API_ORIGIN || "http://api:8000";
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || url.origin !== value) {
    throw new Error("CONSOLE_API_ORIGIN must be scheme://host[:port] and nothing else");
  }
  return url.origin;
}

const nextConfig: NextConfig = {
  output: "standalone",
  outputFileTracingRoot: root,
  turbopack: { root },
  poweredByHeader: false,
  reactStrictMode: true,
  // Forwarded: these four areas, and only plain path segments (no dot, no percent sign), so no
  // encoded "../" can reach another path of the API (webhook, /metrics, /readyz).
  rewrites: async () => [
    {
      source: "/v1/:area(auth|tickets|approvals|live)/:path([A-Za-z0-9_-]+)*",
      destination: `${apiOrigin()}/v1/:area/:path*`,
    },
  ],
  // The content security policy needs a nonce per request: src/proxy.ts.
  headers: async () => [
    {
      source: "/:path*",
      headers: [
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "X-Frame-Options", value: "DENY" },
        { key: "Referrer-Policy", value: "same-origin" },
        { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
        { key: "Cross-Origin-Resource-Policy", value: "same-origin" },
        { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=()" },
      ],
    },
  ],
};

export default nextConfig;
