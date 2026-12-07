import type { VoiceLanguage } from "./stt";

type WorkersAiTtsConfig = {
  mode: "workers-ai";
  model: "@cf/deepgram/aura-2-en" | "@cf/deepgram/aura-2-es";
  speaker: "luna" | "aquila";
};

type GeneratedTtsConfig = {
  mode: "generated-url";
  model: "xai/grok-tts";
  language: "fr";
  voiceId: "ara";
  outputFormat: { codec: "mulaw"; sample_rate: 8000 };
};

export type VoiceTtsConfig = WorkersAiTtsConfig | GeneratedTtsConfig;

/** Keep the existing Aura voices and use a telephony-format French voice. */
export function getVoiceTtsConfig(language: VoiceLanguage): VoiceTtsConfig {
  if (language === "es") {
    return { mode: "workers-ai", model: "@cf/deepgram/aura-2-es", speaker: "aquila" };
  }
  if (language === "fr") {
    return {
      mode: "generated-url",
      model: "xai/grok-tts",
      language: "fr",
      voiceId: "ara",
      outputFormat: { codec: "mulaw", sample_rate: 8000 },
    };
  }
  return { mode: "workers-ai", model: "@cf/deepgram/aura-2-en", speaker: "luna" };
}

/**
 * Grok TTS returns a short-lived audio URL. Only follow HTTPS URLs without
 * embedded credentials or a non-standard port, then stream the returned
 * telephony μ-law body directly to Twilio.
 */
export async function fetchGeneratedTtsAudio(
  audioUrl: unknown,
  fetcher: typeof fetch = fetch,
): Promise<Response> {
  if (typeof audioUrl !== "string") {
    throw new Error("French TTS did not return an audio URL");
  }
  let url: URL;
  try {
    url = new URL(audioUrl);
  } catch {
    throw new Error("French TTS returned an invalid audio URL");
  }
  if (
    url.protocol !== "https:" || url.username || url.password ||
    url.port || !url.hostname || url.hostname === "localhost" ||
    url.hostname.endsWith(".localhost") || url.hostname.endsWith(".local")
  ) {
    throw new Error("French TTS returned an unsafe audio URL");
  }
  const response = await fetcher(url.toString());
  if (!response.ok || !response.body) {
    throw new Error(`French TTS audio fetch failed (HTTP ${response.status})`);
  }
  const contentType = response.headers.get("content-type")?.toLowerCase() ?? "";
  if (!contentType.startsWith("audio/")) {
    throw new Error("French TTS returned a non-audio response");
  }
  return response;
}
