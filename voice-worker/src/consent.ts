export type PersistedTranscriptionConsent = {
  outcome?: unknown;
  transcription_permitted?: unknown;
  disclosure_version?: unknown;
  acknowledged_at?: unknown;
};

/** Only a persisted affirmative decision can authorize live speech-to-text. */
export function hasAffirmativeTranscriptionConsent(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const consent = value as PersistedTranscriptionConsent;
  return consent.outcome === "accepted" && consent.transcription_permitted === true &&
    ["voice-transcription-v2", "voice-transcription-v3"].includes(String(consent.disclosure_version)) &&
    typeof consent.acknowledged_at === "string";
}

/** Caller audio must be dropped unless both consent and the STT socket are ready. */
export function mayForwardMedia(consentPersisted: boolean, socketReady: boolean): boolean {
  return consentPersisted && socketReady;
}

export function mayPersistTranscript(consentPersisted: boolean): boolean {
  return consentPersisted;
}

export function canAcceptConsentDigit(
  disclosureDelivered: boolean, consentPending: boolean, ending: boolean, digit: string,
): digit is "1" | "2" {
  return disclosureDelivered && consentPending && !ending && (digit === "1" || digit === "2");
}

export function consentOutcomeForDigit(digit: string): "accepted" | "declined" | null {
  if (digit === "1") return "accepted";
  if (digit === "2") return "declined";
  return null;
}
