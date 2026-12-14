import test from "node:test";
import assert from "node:assert/strict";
import { resolveCallLanguage } from "../src/language";

test("a call keeps its configured language when Nova-3 detects another language", () => {
  for (const selected of ["en", "es", "fr"] as const) {
    for (const detected of ["en", "es", "fr"] as const) {
      assert.equal(
        resolveCallLanguage(selected, detected),
        selected,
        `selected ${selected} must win over detected ${detected}`,
      );
    }
  }
});

test("unsupported or missing call language uses the documented English default", () => {
  assert.equal(resolveCallLanguage(undefined, "es"), "en");
  assert.equal(resolveCallLanguage("de", "fr"), "en");
});

test("detected language is never used as a fallback when call language is absent", () => {
  assert.equal(resolveCallLanguage(undefined, "fr"), "en");
});
