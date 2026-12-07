import type { VoiceLanguage } from "./stt";

type WorkersAiTtsConfig = { mode:"workers-ai"; model:"@cf/deepgram/aura-2-en"|"@cf/deepgram/aura-2-es"; speaker:"luna"|"aquila" };
type GeneratedTtsConfig = { mode:"generated-url"; model:"xai/grok-tts"; language:"fr"; voiceId:"ara"; outputFormat:{codec:"mulaw";sample_rate:8000} };
export type VoiceTtsConfig = WorkersAiTtsConfig|GeneratedTtsConfig;

/** Keep existing Aura voices and select French telephony-format speech. */
export function getVoiceTtsConfig(language:VoiceLanguage):VoiceTtsConfig {
  if(language==="es") return {mode:"workers-ai",model:"@cf/deepgram/aura-2-es",speaker:"aquila"};
  if(language==="fr") return {mode:"generated-url",model:"xai/grok-tts",language:"fr",voiceId:"ara",outputFormat:{codec:"mulaw",sample_rate:8000}};
  return {mode:"workers-ai",model:"@cf/deepgram/aura-2-en",speaker:"luna"};
}

/** Validate the provider URL before fetching generated audio for Twilio playback. */
export async function fetchGeneratedTtsAudio(audioUrl:unknown,fetcher:typeof fetch=fetch):Promise<Response>{
  if(typeof audioUrl!=="string") throw new Error("French TTS did not return an audio URL");
  let url:URL;
  try{url=new URL(audioUrl);}catch{throw new Error("French TTS returned an invalid audio URL");}
  const host=url.hostname.toLowerCase();
  const ipv4Parts=host.split(".");
  const ipLiteral=host.includes(":")||(ipv4Parts.length===4&&ipv4Parts.every(part=>/^\d{1,3}$/.test(part)));
  if(url.protocol!=="https:"||url.username||url.password||url.port||!host||ipLiteral||host==="localhost"||host.endsWith(".localhost")||host.endsWith(".local")||host.endsWith(".internal")||!host.includes(".")) throw new Error("French TTS returned an unsafe audio URL");
  // Provider-supplied URLs must not redirect to an unvalidated destination.
  const response=await fetcher(url.toString(),{redirect:"error"});
  if(!response.ok||!response.body) throw new Error(`French TTS audio fetch failed (HTTP ${response.status})`);
  const contentType=response.headers.get("content-type")?.toLowerCase()??"";
  if(!contentType.startsWith("audio/")) throw new Error("French TTS returned a non-audio response");
  return response;
}
