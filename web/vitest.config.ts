import { defineConfig } from "vitest/config";

// Route and client regression tests run in Node. The API origin is fixed so
// tests never reach a real service; upstream responses are mocked per test.
export default defineConfig({
  test: {
    environment: "node",
    include: ["tests/**/*.test.ts"],
    env: { VITE_PLATFORM_API_URL: "https://api.example.test" },
  },
});
