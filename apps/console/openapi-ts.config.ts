import { defineConfig } from "@hey-api/openapi-ts";

// Types only: the client is src/api/client.ts. The path is the one from this folder in the
// repository; in the container (/app) the contract is mounted at the same relative place.
export default defineConfig({
  input: "../../specs/001-support-agent/contracts/openapi-console.json",
  output: "src/api/generated",
  plugins: ["@hey-api/typescript"],
});
