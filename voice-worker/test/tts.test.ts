import {test} from "node:test";
import assert from "node:assert/strict";
import {fetchGeneratedTtsAudio,getVoiceTtsConfig} from "../src/tts";

test("English and Spanish retain existing Aura-2 voices",()=>{
 assert.deepEqual(getVoiceTtsConfig("en"),{mode:"workers-ai",model:"@cf/deepgram/aura-2-en",speaker:"luna"});
 assert.deepEqual(getVoiceTtsConfig("es"),{mode:"workers-ai",model:"@cf/deepgram/aura-2-es",speaker:"aquila"});
});
test("French selects Grok TTS with French telephony μ-law 8 kHz settings",()=>{
 assert.deepEqual(getVoiceTtsConfig("fr"),{mode:"generated-url",model:"xai/grok-tts",language:"fr",voiceId:"ara",outputFormat:{codec:"mulaw",sample_rate:8000}});
});
test("French generated audio URL is fetched and returned as an audio stream",async()=>{
 let requested="";const bytes=new Uint8Array([0xff,0x7f,0x80]);
 const response=await fetchGeneratedTtsAudio("https://audio.example.test/generated",async url=>{requested=String(url);return new Response(bytes,{headers:{"content-type":"audio/basic"}});});
 assert.equal(requested,"https://audio.example.test/generated");assert.deepEqual(new Uint8Array(await response.arrayBuffer()),bytes);
});
test("French TTS rejects unsafe URLs without fetching them",async()=>{
 let calls=0;const fetcher:typeof fetch=async()=>{calls++;return new Response("no");};
 await assert.rejects(fetchGeneratedTtsAudio("http://audio.example.test/a",fetcher),/unsafe audio URL/);
 await assert.rejects(fetchGeneratedTtsAudio("https://user:pass@audio.example.test/a",fetcher),/unsafe audio URL/);
 await assert.rejects(fetchGeneratedTtsAudio("https://audio.example.test:8443/a",fetcher),/unsafe audio URL/);assert.equal(calls,0);
});
test("French TTS rejects failed or non-audio responses",async()=>{
 await assert.rejects(fetchGeneratedTtsAudio("https://audio.example.test/a",async()=>new Response("missing",{status:404})),/HTTP 404/);
 await assert.rejects(fetchGeneratedTtsAudio("https://audio.example.test/a",async()=>new Response("<html/>",{headers:{"content-type":"text/html"}})),/non-audio/);
});

test("French TTS fetch forbids redirects to unvalidated destinations",async()=>{
 let redirectMode:RequestRedirect|undefined;
 await fetchGeneratedTtsAudio("https://audio.example.test/a",async(_url,init)=>{redirectMode=init?.redirect;return new Response(new Uint8Array([0xff]),{headers:{"content-type":"audio/basic"}});});
 assert.equal(redirectMode,"error");
 await assert.rejects(fetchGeneratedTtsAudio("https://127.0.0.1/a",async()=>new Response("no")),/unsafe audio URL/);
 await assert.rejects(fetchGeneratedTtsAudio("https://service.internal/a",async()=>new Response("no")),/unsafe audio URL/);
});
