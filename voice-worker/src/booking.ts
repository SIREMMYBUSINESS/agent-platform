export type VoiceBookingResult = {
  handled: boolean;
  responseText?: string;
  intent?: string;
  workflowState?: string;
  appointmentId?: string;
};

export type VoiceBookingInput = {
  apiUrl: string;
  apiKey: string;
  tenantId: string;
  businessId: string;
  callSid: string;
  callerPhone: string;
  turnIndex: number;
  utterance: string;
  language: "en" | "es" | "fr";
};

/**
 * Ask the trusted backend to handle booking-related voice turns.
 * A failed request returns null so the Worker can continue its non-booking
 * receptionist fallback; availability is never guessed in this module.
 */
export async function processVoiceBookingTurn(
  input: VoiceBookingInput,
  fetcher: typeof fetch = fetch,
): Promise<VoiceBookingResult | null> {
  if (
    !input.tenantId || !input.businessId || !/^CA[0-9a-fA-F]{32}$/.test(input.callSid) ||
    !/^\+[1-9][0-9]{6,14}$/.test(input.callerPhone) ||
    !Number.isInteger(input.turnIndex) || input.turnIndex < 1 || input.turnIndex > 100 ||
    !input.utterance.trim() || input.utterance.length > 4000 ||
    !["en", "es", "fr"].includes(input.language)
  ) return null;

  const url = new URL("/voice/calls/turn", input.apiUrl);
  const body = JSON.stringify({
    tenant_id: input.tenantId,
    business_id: input.businessId,
    call_sid: input.callSid,
    caller_phone: input.callerPhone,
    turn_index: input.turnIndex,
    utterance: input.utterance,
    language: input.language,
  });
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const response = await fetcher(url.toString(), {
        method: "POST",
        headers: {
          Authorization: `Bearer ${input.apiKey}`,
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body,
        signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) {
        if ([408, 429, 500, 502, 503, 504].includes(response.status) && attempt === 0) continue;
        return null;
      }
      const result = await response.json() as Record<string, unknown>;
      if (
        result.call_sid !== input.callSid || result.turn_index !== input.turnIndex ||
        typeof result.handled !== "boolean"
      ) return null;
      if (result.handled && (typeof result.response_text !== "string" || !result.response_text.trim())) {
        return null;
      }
      return {
        handled: result.handled,
        responseText: typeof result.response_text === "string" ? result.response_text : undefined,
        intent: typeof result.intent === "string" ? result.intent : undefined,
        workflowState: typeof result.workflow_state === "string" ? result.workflow_state : undefined,
        appointmentId: typeof result.appointment_id === "string" ? result.appointment_id : undefined,
      };
    } catch {
      // The backend's (Call SID, turn index) uniqueness constraint makes the
      // same request safe to retry after a transport timeout.
      if (attempt === 1) return null;
    }
  }
  return null;
}
