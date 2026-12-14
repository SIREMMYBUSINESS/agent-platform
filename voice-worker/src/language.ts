export type VoiceLanguage = "en" | "es" | "fr";

/** Resolve the immutable response language selected by the trusted business configuration. */
export function resolveCallLanguage(
  configuredLanguage: string | undefined,
  _detectedLanguage?: string,
): VoiceLanguage {
  if (configuredLanguage === "es" || configuredLanguage === "fr" || configuredLanguage === "en") {
    return configuredLanguage;
  }
  return "en";
}
