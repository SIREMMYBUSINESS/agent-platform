import assert from "node:assert/strict";
import test from "node:test";
import { TwilioPlaybackAcks } from "../src/playback";

test("a playback mark completes only after the matching Twilio acknowledgement", async () => {
  const tracker = new TwilioPlaybackAcks(100);
  const pending = tracker.register();
  let settled = false;
  void pending.completion.then(() => { settled = true; });

  await Promise.resolve();
  assert.equal(settled, false);
  assert.equal(tracker.acknowledge("unrelated-mark"), false);
  assert.equal(settled, false);
  assert.equal(tracker.acknowledge(pending.name), true);
  assert.equal(await pending.completion, true);
  assert.equal(settled, true);
});

test("clearing buffered audio resolves playback as interrupted", async () => {
  const tracker = new TwilioPlaybackAcks(100);
  const pending = tracker.register();
  tracker.cancelAll();
  assert.equal(await pending.completion, false);
  assert.equal(tracker.acknowledge(pending.name), false);
});

test("a missing Twilio playback acknowledgement times out", async () => {
  const tracker = new TwilioPlaybackAcks(5);
  const pending = tracker.register();
  await assert.rejects(pending.completion, /Twilio playback mark timed out/);
});
