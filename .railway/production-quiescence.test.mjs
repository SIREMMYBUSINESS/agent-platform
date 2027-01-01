import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { stopAndVerify } from "./production-quiescence.mjs";

test("retired combined API/worker stop controller rejects before any Railway request", async () => {
  let requests = 0;
  await assert.rejects(
    stopAndVerify({
      deploymentId: "853adefc-72e1-405d-aa27-9e362faca6b5",
      expectedCommit: "2145f921b240ef52bf80e5df1aba3a03003b5c57",
      authorizeStop: true,
      confirmUpstreamWorkDrained: true,
      fetchImpl: async () => { requests += 1; throw new Error("must not be called"); },
    }),
    /RETIRED_PRODUCTION_STOP_CONTROLLER/,
  );
  assert.equal(requests, 0);
});

test("retired controller contains no Railway mutation or combined-service target", async () => {
  const source = await readFile(new URL("./production-quiescence.mjs", import.meta.url), "utf8");
  assert.match(source, /RETIRED_PRODUCTION_STOP_CONTROLLER/);
  assert.doesNotMatch(source, /deploymentRemove|serviceId|backboard\.railway\.com/);
});
