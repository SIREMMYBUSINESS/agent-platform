import { test } from "node:test";
import assert from "node:assert/strict";
import { processVoiceBookingTurn, type VoiceBookingInput } from "../src/booking";

const input: VoiceBookingInput = {
  apiUrl: "https://platform.example.test",
  apiKey: "voice-gateway-secret",
  tenantId: "tenant-a",
  businessId: "business-a",
  callSid: `CA${"a".repeat(32)}`,
  callerPhone: "+15552223333",
  turnIndex: 1,
  utterance: "I need an appointment for consultation next Tuesday morning",
  language: "en",
};

test("voice booking uses the gateway credential and trusted call scope", async () => {
  let observedUrl = "";
  let observedInit: RequestInit | undefined;
  const result = await processVoiceBookingTurn(input, async (url, init) => {
    observedUrl = String(url);
    observedInit = init;
    return Response.json({
      call_sid: input.callSid, turn_index: 1, handled: true,
      intent: "appointment", response_text: "I can offer Tuesday at 10 AM. Say 1 to choose.",
      workflow_state: "appointment_proposed", appointment_id: "appointment-1", duplicate: false,
    }, { status: 201 });
  });
  assert.equal(observedUrl, "https://platform.example.test/voice/calls/turn");
  assert.equal((observedInit?.headers as Record<string, string>).Authorization, "Bearer voice-gateway-secret");
  const body = JSON.parse(String(observedInit?.body));
  assert.equal(body.tenant_id, input.tenantId);
  assert.equal(body.business_id, input.businessId);
  assert.equal(body.call_sid, input.callSid);
  assert.equal(body.caller_phone, input.callerPhone);
  assert.equal(body.turn_index, 1);
  assert.equal(body.utterance, input.utterance);
  assert.equal(body.language, "en");
  assert.deepEqual(result, {
    handled: true,
    responseText: "I can offer Tuesday at 10 AM. Say 1 to choose.",
    intent: "appointment",
    workflowState: "appointment_proposed",
    appointmentId: "appointment-1",
  });
});

test("unhandled turns return false so the Worker may use its normal receptionist", async () => {
  const result = await processVoiceBookingTurn(input, async () => Response.json({
    call_sid: input.callSid, turn_index: 1, handled: false, intent: "question",
    response_text: null, workflow_state: null, appointment_id: null, duplicate: false,
  }));
  assert.deepEqual(result, {
    handled: false, intent: "question", responseText: undefined,
    workflowState: undefined, appointmentId: undefined,
  });
});

test("backend failures do not fabricate a booking result", async () => {
  const result = await processVoiceBookingTurn(input, async () => new Response("unavailable", { status: 503 }));
  assert.equal(result, null);
});

test("invalid call scope and turn indexes are rejected before fetch", async () => {
  let calls = 0;
  const fetcher: typeof fetch = async () => { calls++; return Response.json({ handled: false }); };
  assert.equal(await processVoiceBookingTurn({ ...input, callerPhone: "555-1234" }, fetcher), null);
  assert.equal(await processVoiceBookingTurn({ ...input, turnIndex: 101 }, fetcher), null);
  assert.equal(calls, 0);
});


test("retries transient HTTP failures with the identical Call SID and turn index", async () => {
  const attempts: Array<{ turn_index: number; utterance: string }> = [];
  let call = 0;
  const result = await processVoiceBookingTurn(input, async (_url, init) => {
    call++;
    attempts.push(JSON.parse(String(init?.body)) as { turn_index: number; utterance: string });
    if (call === 1) return new Response("temporary", { status: 503 });
    return Response.json({
      call_sid: input.callSid, turn_index: input.turnIndex, handled: true,
      intent: "appointment", response_text: "I have offered available times.",
      workflow_state: "appointment_proposed", appointment_id: "appointment-2", duplicate: true,
    });
  });
  assert.equal(call, 2);
  assert.deepEqual(attempts[0], attempts[1]);
  assert.deepEqual(result, {
    handled: true,
    responseText: "I have offered available times.",
    intent: "appointment",
    workflowState: "appointment_proposed",
    appointmentId: "appointment-2",
  });
});


test("retries a transport timeout with the identical call turn before returning a result", async () => {
  const requestBodies: string[] = [];
  let calls = 0;
  const result = await processVoiceBookingTurn(input, async (_url, init) => {
    calls++;
    requestBodies.push(String(init?.body));
    if (calls === 1) throw new Error("connection reset after request dispatch");
    return Response.json({
      call_sid: input.callSid, turn_index: input.turnIndex, handled: false,
      intent: "question", response_text: null, workflow_state: null,
      appointment_id: null, duplicate: true,
    });
  });
  assert.equal(calls, 2);
  assert.equal(requestBodies[0], requestBodies[1]);
  assert.equal(result?.handled, false);
});

test("does not accept a response for a different call or turn index", async () => {
  const result = await processVoiceBookingTurn(input, async () => Response.json({
    call_sid: `CA${"b".repeat(32)}`, turn_index: 2, handled: true,
    response_text: "A time is available.",
  }));
  assert.equal(result, null);
});


test("voice booking sends the detected Spanish language to the existing endpoint", async () => {
  let observed: Record<string, unknown> | undefined;
  const spanishInput = {
    ...input, utterance: "Quiero reservar una cita para consulta", language: "es" as const,
  };
  const result = await processVoiceBookingTurn(spanishInput, async (_url, init) => {
    observed = JSON.parse(String(init?.body)) as Record<string, unknown>;
    return Response.json({
      call_sid: spanishInput.callSid, turn_index: spanishInput.turnIndex, handled: true,
      intent: "appointment", response_text: "Puedo ofrecerle el martes a las diez.",
      workflow_state: "appointment_proposed", appointment_id: "appointment-es",
    });
  });
  assert.equal(observed?.language, "es");
  assert.equal(result?.responseText, "Puedo ofrecerle el martes a las diez.");
});

test("unsupported language is rejected before a backend request", async () => {
  let calls = 0;
  const invalid = { ...input, language: "fr" as "en" | "es" };
  const result = await processVoiceBookingTurn(invalid, async () => {
    calls += 1;
    return Response.json({ handled: false });
  });
  assert.equal(result, null);
  assert.equal(calls, 0);
});
