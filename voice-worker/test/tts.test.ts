import { test } from "node:test";
import assert from "node:assert/strict";
import { fetchGeneratedTtsAudio, getVoiceTtsConfig } from "../src/tts";

test("English and Spanish retain their existing Aura-2 voice selections", () => {
  assert.deepEqual(getVoiceTtsConfig("en"), {
    mode: "workers-ai", model: "@cf/deepgram/aura-2-en", speaker: "luna",
  });
  assert.deepEqual(getVoiceTtsConfig("es"), {
    mode: "workers-ai", model: "@cf/deepgram/aura-2-es", speaker: "aquila",
  });
});

test("French uses Grok TTS with French language and telephony μ-law at 8 kHz", () => {
  assert.deepEqual(getVoiceTtsConfig("fr"), {
    mode: "generated-url",
    model: "xai/grok-tts",
    language: "fr",
    voiceId: "ara",
    outputFormat: { codec: "mulaw", sample_rate: 8000 },
  });
});

test("French TTS audio URL is fetched and streamed as a response body", async () => {
  let requested = "";
  const bytes = new Uint8Array([0xff, 0x7f, 0x80]);
  const response = await fetchGeneratedTtsAudio(
    "https://audio.example.test/generated-call-audio",
    async (url) => {
      requested = String(url);
      return new Response(bytes, { headers: { "content-type": "audio/basic" } });
    },
  );
  assert.equal(requested, "https://audio.example.test/generated-call-audio");
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes);
});

test("French TTS rejects non-HTTPS and credential-bearing audio URLs", async () => {
  let calls = 0;
  const fetcher: typeof fetch = async () => {
    calls += 1;
    return new Response(new Uint8Array([0xff]));
  };
  await assert.rejects(fetchGeneratedTtsAudio("http://audio.example.test/a", fetcher), /unsafe audio URL/);
  await assert.rejects(fetchGeneratedTtsAudio("https://user:pass@audio.example.test/a", fetcher), /unsafe audio URL/);
  await assert.rejects(fetchGeneratedTtsAudio("https://audio.example.test:8443/a", fetcher), /unsafe audio URL/);
  assert.equal(calls, 0);
});

test("French TTS fails closed when the generated audio URL cannot be fetched", async () => {
  await assert.rejects(
    fetchGeneratedTtsAudio("https://audio.example.test/a", async () => new Response("missing", { status: 404 })),
    /audio fetch failed \(HTTP 404\)/,
  );
});


test("French TTS rejects an HTML or JSON response instead of streaming it to Twilio", async () => {
  await assert.rejects(
    fetchGeneratedTtsAudio(
      "https://audio.example.test/a",
      async () => new Response("<html>error</html>", { headers: { "content-type": "text/html" } }),
    ),
    /non-audio response/,
  );
});
