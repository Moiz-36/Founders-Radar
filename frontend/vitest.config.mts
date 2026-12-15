import path from "node:path";
import { defineConfig } from "vitest/config";

// Unit tests for frontend logic (lib/, small pure helpers). jsdom provides window and
// sessionStorage, which the add-company draft store uses.
export default defineConfig({
  resolve: { alias: { "@": path.resolve(__dirname, ".") } },
  test: {
    environment: "jsdom",
    include: ["**/*.test.ts"],
    exclude: ["node_modules/**", ".next/**", ".next-e2e/**", "e2e/**"],
  },
});
