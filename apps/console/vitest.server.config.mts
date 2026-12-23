import { defineConfig } from "vitest/config";

// The built server (`npm run test:server` builds it for the stub's address) against a stub API.
export default defineConfig({
  test: { environment: "node", include: ["tests/server/**/*.test.ts"], testTimeout: 20_000 },
});
