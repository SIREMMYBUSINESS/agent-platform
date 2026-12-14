# Cloudflare voice receptionist

This Worker owns Twilio's incoming-call webhook and media WebSocket. `ReceptionistAgent` is one SQLite-backed Durable Object per Twilio CallSid. `VoiceAdmission` is one SQLite-backed Durable Object per Twilio AccountSid.

## Staging configuration

Wrangler's canonical configuration is `wrangler.jsonc`.

- `PUBLIC_ORIGIN`: exact HTTPS origin assigned to this Voice Worker, without a trailing slash.
- `PLATFORM_API_URL`: platform FastAPI origin, without a path or trailing slash.
- `TWILIO_ACCOUNT_SID`: optional expected Twilio account SID. If configured, signed webhooks from another account are rejected.

Runtime secrets (never commit): `TWILIO_AUTH_TOKEN`, `PLATFORM_API_KEY`, and `STREAM_SECRET`.

## Inbound admission policy

After Twilio's signature is validated, the webhook delegates admission to `VoiceAdmission`, keyed by the signed `AccountSid`.

1. A durable CallSid response lookup runs first. A duplicate webhook returns the stored TwiML and consumes no additional rate-limit token or resolver lookup.
2. The account-wide rolling window permits at most 60 new CallSids in 60 seconds, across all numbers on that Twilio account.
3. A positive-only E.164-to-business mapping cache has a 30-second TTL.
4. The resolved tenant/business receives its configured `voice_calls_per_minute` rolling-window budget. The default is 10/minute and the platform allows values from 1 to 60.
5. A rejected call receives HTTP 200 TwiML with a short busy message and Hangup. No source-IP limiter is used.

Only successful number mappings are cached. Unknown numbers, invalid mappings, and platform failures are never cached. The account ceiling is checked before number resolution; the business budget is checked after the tenant/business is known.

The per-account Durable Object serializes admission decisions and stores successful webhook responses for 24 hours. Its counters are durable and shared across Worker isolates.

## Local checks

From this directory:

```sh
npm ci
npm run typecheck
npm test
npx wrangler deploy --dry-run
```

A dry run does not deploy the Worker. A real deployment must be explicitly initiated through the staging-only deployment workflow after Cloudflare credentials, Durable Object migrations, runtime secrets, public origin and backend token are verified.

## Incoming call flow

Configure Twilio's incoming-call webhook only after the Worker is deployed and tested. The webhook validates Twilio's HMAC-SHA1 signature against the configured canonical public URL, then admission creates a tenant-bound signed media-stream URL. The WebSocket handler verifies that token before routing the socket to the per-call Durable Object.


## Realtime Nova-3 speech recognition

Realtime STT connects through the Cloudflare AI Gateway WebSocket endpoint using the Workers outbound `fetch()` Upgrade contract. Configure `CF_ACCOUNT_ID` and `AI_GATEWAY_NAME` as Worker variables, and `AI_GATEWAY_AUTH_TOKEN` as a Worker secret. Do not put the token in `wrangler.jsonc`, source files, or CI logs.

Twilio's 8 kHz G.711 Î¼-law media frames are decoded and upsampled to 16 kHz linear PCM16 before being sent to Deepgram Nova-3. Interim results and incomplete final segments are ignored; completed utterances are deduplicated and queued serially. Socket generations reject stale events, and call finalization closes the provider socket and preserves the existing transcript-retention schedule.

If STT cannot open or the provider socket fails, the per-call Durable Object attempts to update the active Twilio Call resource with a fixed fallback TwiML response. This requires the existing `TWILIO_ACCOUNT_SID` and `TWILIO_AUTH_TOKEN` runtime configuration. If that REST update fails, the Worker logs a sanitized failure and can only attempt a Media Stream clear; it does not claim that fallback audio played.

## Consent-gated appointment booking

After the caller has affirmatively consented and the platform has persisted that decision, the Durable Object creates the idempotent CRM call-capture record before opening the normal conversation. Each completed caller utterance is first sent to `POST /voice/calls/turn` with the signed stream's tenant, business, Call SID and caller number, plus a monotonically increasing turn index. The endpoint accepts only the existing voice-gateway credential and revalidates the stored consent, call capture, caller and tenant/business scope.

Appointment availability, proposals and confirmations are handled by the platform's existing tenant-scoped scheduler. The Worker speaks a returned booking response; it does not generate availability or create appointments itself. Other questions fall back to the standard receptionist. The backend stores only a keyed input digest and booking outcome for turn idempotency, not the spoken utterance. Spoken transcripts remain in the Durable Object's existing transcript store and its configured 30-day retention/purge flow.


## English, Spanish and French calls

Nova-3 runs in multilingual mode with English, Spanish and French language hints. Each completed utterance carries its detected dominant language for transcription diagnostics, including per-word voting for code-switched speech. Response language is fixed for the entire call from the trusted business `default_language` returned by `/voice/resolve-number`; that value is included in the signed stream scope. Nova-3 detection never overrides it. The same selected language controls the consent disclosure, greeting, booking request, receptionist prompt, TTS voice, error messages and provider fallback. Unsupported or missing business language safely defaults to English. Callers may speak another language, but the receptionist does not switch response languages mid-call.

English and Spanish audio replies retain their existing Deepgram Aura-2 voices. French replies use xAI Grok TTS through Cloudflare's AI binding, with French language selection, the warm `ara` voice, and G.711 μ-law output at 8 kHz for Twilio Media Streams. French TTS is a third-party, metered provider path billed per generated character. The Worker validates the returned HTTPS audio URL and audio content type before streaming; any provider, URL-fetch, or playback failure enters the existing fail-closed Twilio fallback path rather than silently switching languages or claiming playback succeeded. Validate this path in staging before production use.

Automated tests mock the TTS selection and audio-fetch boundary. They do not invoke the live xAI/Grok provider and incur no paid TTS usage. Do not add live paid TTS requests to ordinary CI.

The call disclosure is spoken once in the selected call language before DTMF consent can be accepted. New calls persist disclosure version `voice-transcription-v3`; in-flight version `voice-transcription-v2` acceptance remains readable. Declined, unanswered, failed, or missing consent continues to block STT and transcript persistence.


### Outbound playback acknowledgement

The Worker sends a Twilio `mark` after each outbound TTS response and waits for the matching playback acknowledgement before treating the audio as delivered. The consent gate remains closed until the single localized disclosure has reached playback completion. A missing acknowledgement times out closed; barge-in and stream cleanup cancel outstanding playback marks.
