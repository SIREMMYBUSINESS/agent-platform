import { test } from "node:test";
import assert from "node:assert/strict";
import {
  canAcceptConsentDigit,
  consentOutcomeForDigit,
  hasAffirmativeTranscriptionConsent,
  mayForwardMedia,
  mayPersistTranscript,
} from "../src/consent";

test("only an explicitly persisted accepted decision permits transcription", () => {
  const persistedAcceptance = {
    outcome: "accepted", transcription_permitted: true,
    disclosure_version: "voice-transcription-v2", acknowledged_at: "2026-11-30T00:00:00Z",
  };
  assert.equal(hasAffirmativeTranscriptionConsent(persistedAcceptance), true);
  assert.equal(hasAffirmativeTranscriptionConsent({
    ...persistedAcceptance, disclosure_version: "voice-transcription-v3",
  }), true);
  assert.equal(hasAffirmativeTranscriptionConsent({ ...persistedAcceptance, acknowledged_at: null }), false);
  assert.equal(hasAffirmativeTranscriptionConsent({ ...persistedAcceptance, disclosure_version: "v1" }), false);
  assert.equal(hasAffirmativeTranscriptionConsent({ ...persistedAcceptance, transcription_permitted: false }), false);
  assert.equal(hasAffirmativeTranscriptionConsent({ outcome: "declined", transcription_permitted: false }), false);
  assert.equal(hasAffirmativeTranscriptionConsent({ outcome: "unanswered", transcription_permitted: false }), false);
  assert.equal(hasAffirmativeTranscriptionConsent(undefined), false);
  assert.equal(hasAffirmativeTranscriptionConsent({ outcome: "accepted" }), false);
});

test("media is forwarded only after consent and an STT socket are both ready", () => {
  assert.equal(mayForwardMedia(false, false), false);
  assert.equal(mayForwardMedia(false, true), false);
  assert.equal(mayForwardMedia(true, false), false);
  assert.equal(mayForwardMedia(true, true), true);
  assert.equal(mayPersistTranscript(false), false);
  assert.equal(mayPersistTranscript(true), true);
});

test("DTMF cannot be accepted until the disclosure has finished", () => {
  assert.equal(canAcceptConsentDigit(false, true, false, "1"), false);
  assert.equal(canAcceptConsentDigit(true, false, false, "1"), false);
  assert.equal(canAcceptConsentDigit(true, true, true, "1"), false);
  assert.equal(canAcceptConsentDigit(true, true, false, "3"), false);
  assert.equal(canAcceptConsentDigit(true, true, false, "1"), true);
  assert.equal(canAcceptConsentDigit(true, true, false, "2"), true);
});

test("only the explicit DTMF choices produce a consent outcome", () => {
  assert.equal(consentOutcomeForDigit("1"), "accepted");
  assert.equal(consentOutcomeForDigit("2"), "declined");
  assert.equal(consentOutcomeForDigit("3"), null);
  assert.equal(consentOutcomeForDigit(""), null);
});
