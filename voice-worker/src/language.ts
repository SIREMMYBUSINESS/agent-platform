export type VoiceLanguage = "en" | "es" | "fr";

/**
 * Current behavior before the fixed-per-call language change.
 * Nova-3's detected language currently drives the response locale.
 */
export function resolveCallLanguage(
  _configuredLanguage: string | undefined,
  detectedLanguage: string | undefined,
): VoiceLanguage {
  if (detectedLanguage === "es" || detectedLanguage === "fr" || detectedLanguage === "en") {
    return detectedLanguage;
  }
  return "en";
}
