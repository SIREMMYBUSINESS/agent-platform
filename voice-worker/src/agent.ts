import { cancelHangupSchedule } from "./schedule";
import { Agent, type Connection, type ConnectionContext, type WSMessage } from "agents";
import type { Env } from "./types";
import type { VoiceLanguage } from "./stt";
import { resolveCallLanguage } from "./language";
import { parseStreamPath, verifyStreamToken } from "./twilio";
import { redirectCallToFallback } from "./call-fallback";
import { decodeMulaw8kToLinear16k } from "./audio";
import { processVoiceBookingTurn } from "./booking";
import { TwilioPlaybackAcks } from "./playback";
import { fetchGeneratedTtsAudio, getVoiceTtsConfig } from "./tts";
import { canAcceptConsentDigit, consentOutcomeForDigit, hasAffirmativeTranscriptionConsent, mayForwardMedia, mayPersistTranscript } from "./consent";
import {
  closeSocketSafely,
  FinalTranscriptDeduplicator,
  getCompletedTranscript,
  isCurrentSocketGeneration,
  isNova3SpeechStarted,
  openNova3WebSocket,
  parseNova3Message,
} from "./stt";

// ---- Model contracts: verify against the live Workers AI model schemas before production. ----
const LLM_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
// -----------------------------------------------------------------------------------------------

const MAX_CALL_SECONDS = 15 * 60;
const TRANSCRIPT_RETENTION_SECONDS = 30 * 24 * 60 * 60;
const FRAME_BYTES = 160; // 20 ms of 8 kHz mu-law
const BARGE_IN_GUARD_MS = 400; // ignore speech-start right after we begin speaking (line echo)
const SENTENCE_END = /[.!?]\s/;

const SYSTEM_PROMPTS = {
  en: `You are a polite phone receptionist. Answer in natural English.
Keep every reply to one or two short spoken sentences. No lists, no markdown.
Booking decisions must come only from the trusted booking endpoint.
Never invent availability, prices, appointment status, or policies.
If the caller describes a medical or safety emergency, tell them to hang up and call their local emergency number immediately.`,
  es: `Eres una persona amable que atiende llamadas telefónicas. Responde en español natural.
Mantén cada respuesta en una o dos frases breves, sin listas ni formato Markdown.
Las decisiones de reserva solo pueden proceder del servicio de reservas autorizado.
Nunca inventes disponibilidad, precios, estado de citas ni políticas.
Si la persona describe una emergencia médica o de seguridad, dile que cuelgue y llame inmediatamente al número local de emergencias.`,
  fr: `Vous êtes un réceptionniste téléphonique poli. Répondez en français naturel.
Gardez chaque réponse à une ou deux phrases courtes, sans listes ni Markdown.
Les décisions de réservation doivent provenir uniquement du service de réservation autorisé.
N’inventez jamais de disponibilités, de prix, de statut de rendez-vous ou de politiques.
En cas d’urgence médicale ou de sécurité, demandez à la personne de raccrocher et d’appeler immédiatement le numéro d’urgence local.`,
} as const;

const GREETING_EN = "Thanks for calling. How can I help you today?";
const TRANSCRIPTION_DISCLOSURE_EN =
  "This call may be transcribed live. It is stored up to 30 days, then deleted. Press 1 to agree or 2 to decline. Without a choice, transcription stays off.";
const TRANSCRIPTION_DISCLOSURE_ES =
  "Esta llamada puede transcribirse en vivo. Se guarda hasta 30 días y luego se elimina. Presione 1 para aceptar o 2 para rechazar. Sin respuesta, la transcripción se desactiva.";

const CALL_MESSAGES: Record<VoiceLanguage, {
  greeting: string; disclosure: string; lookupFailure: string;
  declined: string; consentSaveFailure: string; unanswered: string;
}> = {
  en: {
    greeting: GREETING_EN,
    disclosure: TRANSCRIPTION_DISCLOSURE_EN,
    lookupFailure: "We cannot verify transcription consent right now, so transcription will remain off. Please try calling again later.",
    declined: "Thank you. We will not transcribe this call. Please contact the business again if you need assistance.",
    consentSaveFailure: "We could not save your choice, so transcription will remain off. Please try calling again later.",
    unanswered: "No choice was received. We will not transcribe this call. Please contact the business again if you need assistance.",
  },
  es: {
    greeting: "Gracias por llamar. ¿Cómo puedo ayudarle hoy?",
    disclosure: TRANSCRIPTION_DISCLOSURE_ES,
    lookupFailure: "No podemos verificar el consentimiento para transcribir ahora, por lo que la transcripción permanecerá desactivada. Inténtelo de nuevo más tarde.",
    declined: "Gracias. No transcribiremos esta llamada. Comuníquese nuevamente con el negocio si necesita ayuda.",
    consentSaveFailure: "No pudimos guardar su elección, por lo que la transcripción permanecerá desactivada. Inténtelo de nuevo más tarde.",
    unanswered: "No recibimos ninguna elección. No transcribiremos esta llamada. Comuníquese nuevamente con el negocio si necesita ayuda.",
  },
  fr: {
    greeting: "Merci pour votre appel. Comment puis-je vous aider aujourd’hui ?",
    disclosure: "Cet appel peut être transcrit en direct. La transcription est conservée jusqu’à 30 jours, puis supprimée. Appuyez sur 1 pour accepter ou sur 2 pour refuser. Sans choix, la transcription reste désactivée.",
    lookupFailure: "Nous ne pouvons pas vérifier le consentement à la transcription pour le moment. La transcription restera désactivée. Veuillez rappeler plus tard.",
    declined: "Merci. Nous ne transcrirons pas cet appel. Veuillez recontacter l’entreprise si vous avez besoin d’aide.",
    consentSaveFailure: "Nous n’avons pas pu enregistrer votre choix. La transcription restera désactivée. Veuillez rappeler plus tard.",
    unanswered: "Aucun choix n’a été reçu. Nous ne transcrirons pas cet appel. Veuillez recontacter l’entreprise si vous avez besoin d’aide.",
  },
};
// Tenant scope is set only from the signed stream path (verified in onConnect), never from caller input.
type CallState = {
  callSid?: string;
  tenantId?: string;
  businessId?: string;
  defaultLanguage?: VoiceLanguage;
  streamSid?: string;
  speaking?: boolean;
  turns?: number;
  voiceTurnIndex?: number;
  hangupScheduleId?: string;
  consentTimeoutScheduleId?: string;
  callerPhone?: string;
  transcriptionPermitted?: boolean;
  callCaptureDone?: boolean;
};

type ChatMsg = { role: "system" | "user" | "assistant"; content: string };

function logStreamFailure(stage: string, error: unknown) {
  const err = error instanceof Error ? error : new Error(String(error));
  console.warn(JSON.stringify({
    event: "stream_stage_failed",
    stage,
    error_name: err.name,
    error_message: err.message.slice(0, 200),
  }));
}

export class ReceptionistAgent extends Agent<Env, CallState> {
  // The active Nova-3 connection is an outbound WebSocket. Cloudflare does not
  // hibernate a Durable Object while an outbound connection remains open, so
  // the call stays resident without the removed Agents SDK hibernate override.

  initialState: CallState = {};

  private stt?: WebSocket;
  private sttMessageQueue: Promise<void> = Promise.resolve();
  private utteranceQueue: Promise<void> = Promise.resolve();
  private finalTranscriptDeduplicator = new FinalTranscriptDeduplicator();
  private fallbackStarted = false;
  private history: ChatMsg[] = [];
  private turn = 0;
  private speaking = false;
  private speakStartedAt = 0;
  private finalized = false;
  private ending = false;
  private socketGeneration = 0;
  private started = false;
  private transcriptionPermitted = false;
  private consentPending = false;
  private consentDecisionInFlight = false;
  private disclosureDeliveredAt?: string;
  private activeConnection?: Connection;
  private callCaptureInFlight = false;
  private readonly playbackAcks = new TwilioPlaybackAcks();

  async onStart() {
    this.sql`CREATE TABLE IF NOT EXISTS transcript (
      id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, text TEXT NOT NULL, ts INTEGER NOT NULL)`;
  }

  /** Defense in depth: the Worker already verified the token, the Durable Object checks it again. */
  async onConnect(conn: Connection, ctx: ConnectionContext) {
    const parsed = parseStreamPath(new URL(ctx.request.url).pathname);
    if (!parsed || !(await verifyStreamToken(this.env.STREAM_SECRET, parsed))) {
      conn.close(1008, "unauthorized");
      return;
    }
    this.setState({
      ...this.state, callSid: parsed.callSid, tenantId: parsed.tenantId,
      businessId: parsed.businessId, defaultLanguage: parsed.defaultLanguage, callerPhone: parsed.callerPhone,
    });
  }

  async onMessage(conn: Connection, message: WSMessage) {
    this.activeConnection = conn;
    if (typeof message !== "string") return;
    let msg: any;
    try {
      msg = JSON.parse(message);
    } catch {
      return;
    }

    switch (msg.event) {
      case "start": {
        // Only accept a start for the call this socket was authorized for, and only once.
        if (this.started || !this.state.callSid || msg.start?.callSid !== this.state.callSid) {
          conn.close(1008, "unauthorized");
          return;
        }
        this.started = true;
        this.setState({ ...this.state, streamSid: msg.start?.streamSid });
        const hangupSchedule = await this.schedule(MAX_CALL_SECONDS, "hangup", {});
        this.setState({ ...this.state, hangupScheduleId: hangupSchedule.id });
        await this.startConsentFlow(conn);
        break;
      }
      case "mark": {
        const name = msg.mark?.name;
        if (typeof name === "string") this.playbackAcks.acknowledge(name);
        break;
      }
      case "dtmf": {
        const digit = String(msg.dtmf?.digit ?? "");
        if (canAcceptConsentDigit(Boolean(this.disclosureDeliveredAt), this.consentPending, this.ending, digit)) {
          await this.handleConsentDigit(conn, digit);
        }
        break;
      }
      case "media": {
        // Media is deliberately discarded until the backend confirms affirmative consent.
        const stt = this.stt;
        if (mayForwardMedia(this.transcriptionPermitted, Boolean(stt && stt.readyState === WebSocket.OPEN)) && stt && msg.media?.payload) {
          const mulaw = decodeBase64(msg.media.payload);
          const pcm16 = decodeMulaw8kToLinear16k(mulaw);
          stt.send(pcm16.buffer.slice(pcm16.byteOffset, pcm16.byteOffset + pcm16.byteLength) as ArrayBuffer);
        }
        break;
      }
      case "stop":
        await this.finalizeCall();
        break;
    }
  }

  async onClose() {
    await this.finalizeCall();
  }


  private callLanguage(): VoiceLanguage {
    return resolveCallLanguage(this.state.defaultLanguage);
  }

  private consentUrl(): URL {
    if (!this.state.callSid || !this.state.tenantId || !this.state.businessId) {
      throw new Error("trusted call scope is unavailable");
    }
    const url = new URL("/voice/transcription-consent", this.env.PLATFORM_API_URL);
    url.searchParams.set("tenant_id", this.state.tenantId);
    url.searchParams.set("business_id", this.state.businessId);
    url.searchParams.set("call_sid", this.state.callSid);
    if (this.state.callerPhone) url.searchParams.set("caller_phone", this.state.callerPhone);
    return url;
  }

  private async loadConsent(): Promise<"accepted" | "declined" | "unanswered" | "missing"> {
    const response = await fetch(this.consentUrl().toString(), {
      headers: { Authorization: `Bearer ${this.env.PLATFORM_API_KEY}`, Accept: "application/json" },
      signal: AbortSignal.timeout(3000),
    });
    if (response.status === 404) return "missing";
    if (!response.ok) throw new Error(`consent lookup failed (HTTP ${response.status})`);
    const body = await response.json() as {
      outcome?: unknown; transcription_permitted?: unknown;
      disclosure_version?: unknown; acknowledged_at?: unknown;
    };
    if (hasAffirmativeTranscriptionConsent(body) &&
        ["voice-transcription-v2", "voice-transcription-v3"].includes(String(body.disclosure_version)) &&
        typeof body.acknowledged_at === "string") return "accepted";
    if (body.outcome === "declined") return "declined";
    if (body.outcome === "unanswered") return "unanswered";
    throw new Error("consent lookup returned an invalid decision");
  }

  private async startConsentFlow(conn: Connection) {
    let outcome: "accepted" | "declined" | "unanswered" | "missing";
    try {
      outcome = await this.loadConsent();
    } catch (error) {
      logStreamFailure("consent_lookup", error);
      const language = this.callLanguage();
      await this.say(conn, CALL_MESSAGES[language].lookupFailure, language);
      await this.finalizeCall();
      return;
    }
    if (outcome === "accepted") {
      this.transcriptionPermitted = true;
      this.setState({ ...this.state, transcriptionPermitted: true });
      // Persist the contact/lead capture before allowing the conversation to
      // reach the booking endpoint. STT remains consent-gated independently.
      await this.persistCallCapture();
      try {
        await this.openStt(conn);
        console.log(JSON.stringify({ event: "stream_stt_open_ok", consent: "persisted" }));
        // Keep one short opening; subsequent replies follow each completed utterance.
        const language = this.callLanguage();
        await this.say(conn, CALL_MESSAGES[language].greeting, language);
      } catch (error) {
        logStreamFailure("stt_open", error);
        await this.fallback(conn);
      }
      return;
    }
    if (outcome === "declined" || outcome === "unanswered") {
      const language = this.callLanguage();
      await this.say(conn, CALL_MESSAGES[language].declined, language);
      await this.finalizeCall();
      return;
    }

    // Do not accept DTMF until the complete disclosure has been sent to Twilio.
    this.consentPending = false;
    try {
      const language = this.callLanguage();
      const disclosureSent = await this.say(conn, CALL_MESSAGES[language].disclosure, language);
      if (!disclosureSent) {
        this.consentPending = false;
        await this.finalizeCall();
        return;
      }
      this.disclosureDeliveredAt = new Date().toISOString();
      this.consentPending = true;
      const timeout = await this.schedule(20, "consentTimeout", {});
      this.setState({ ...this.state, consentTimeoutScheduleId: timeout.id });
    } catch (error) {
      logStreamFailure("consent_disclosure", error);
      this.consentPending = false;
      await this.finalizeCall();
    }
  }

  private async persistConsent(outcome: "accepted" | "declined" | "unanswered"): Promise<boolean> {
    if (!this.state.callSid || !this.state.tenantId || !this.state.businessId || !this.disclosureDeliveredAt) return false;
    try {
      const response = await fetch(new URL("/voice/transcription-consent", this.env.PLATFORM_API_URL), {
        method: "POST",
        headers: {
          Authorization: `Bearer ${this.env.PLATFORM_API_KEY}`,
          "Content-Type": "application/json", Accept: "application/json",
        },
        body: JSON.stringify({
          tenant_id: this.state.tenantId, business_id: this.state.businessId,
          call_sid: this.state.callSid, caller_phone: this.state.callerPhone ?? null,
          outcome, disclosure_delivered_at: this.disclosureDeliveredAt,
        }),
        signal: AbortSignal.timeout(3000),
      });
      if (!response.ok) {
        logStreamFailure("consent_persist", new Error(`consent persistence failed (HTTP ${response.status})`));
        return false;
      }
      return true;
    } catch (error) {
      logStreamFailure("consent_persist", error);
      return false;
    }
  }

  private async handleConsentDigit(conn: Connection, digit: "1" | "2") {
    if (!this.consentPending || this.consentDecisionInFlight || this.ending) return;
    const outcome = consentOutcomeForDigit(digit);
    if (!outcome) return;
    this.consentDecisionInFlight = true;
    // The persistence acknowledgment is the gate: never open STT before it succeeds.
    if (!(await this.persistConsent(outcome))) {
      this.consentPending = false;
      this.consentDecisionInFlight = false;
      const language = this.callLanguage();
      await this.say(conn, CALL_MESSAGES[language].consentSaveFailure, language);
      await this.finalizeCall();
      return;
    }
    this.consentPending = false;
    this.consentDecisionInFlight = false;
    if (this.ending) return;
    await cancelHangupSchedule(
      this.state.consentTimeoutScheduleId,
      (id) => this.cancelSchedule(id),
      (error) => logStreamFailure("consent_timeout_cancel", error),
    );
    if (outcome === "declined") {
      const language = this.callLanguage();
      await this.say(conn, CALL_MESSAGES[language].declined, language);
      await this.finalizeCall();
      return;
    }
    this.transcriptionPermitted = true;
    this.setState({ ...this.state, transcriptionPermitted: true });
    await this.persistCallCapture();
    try {
      await this.openStt(conn);
      console.log(JSON.stringify({ event: "stream_stt_open_ok", consent: "accepted" }));
      // Keep one short opening; subsequent replies follow each completed utterance.
      const language = this.callLanguage();
      await this.say(conn, CALL_MESSAGES[language].greeting, language);
    } catch (error) {
      logStreamFailure("stt_open", error);
      await this.fallback(conn);
    }
  }

  async consentTimeout() {
    if (!this.consentPending || this.consentDecisionInFlight || this.transcriptionPermitted || this.ending) return;
    this.consentDecisionInFlight = true;
    await this.persistConsent("unanswered");
    this.consentPending = false;
    this.consentDecisionInFlight = false;
    if (this.activeConnection) {
      const language = this.callLanguage();
      await this.say(this.activeConnection, CALL_MESSAGES[language].unanswered, language);
    }
    await this.finalizeCall();
  }

  private async persistCallCapture(): Promise<boolean> {
    if (this.state.callCaptureDone) return true;
    if (this.callCaptureInFlight || !this.state.callerPhone ||
        !this.state.callSid || !this.state.tenantId || !this.state.businessId) return false;
    this.callCaptureInFlight = true;
    try {
      const response = await fetch(new URL("/voice/calls/capture", this.env.PLATFORM_API_URL), {
        method: "POST",
        headers: {
          Authorization: `Bearer ${this.env.PLATFORM_API_KEY}`,
          "Content-Type": "application/json", Accept: "application/json",
        },
        body: JSON.stringify({
          tenant_id: this.state.tenantId, business_id: this.state.businessId,
          call_sid: this.state.callSid, caller_phone: this.state.callerPhone,
        }),
        signal: AbortSignal.timeout(5000),
      });
      if (response.ok) {
        this.setState({ ...this.state, callCaptureDone: true });
        return true;
      }
      if (response.status === 409 || response.status === 404) {
        logStreamFailure("call_capture", new Error(`call capture rejected (HTTP ${response.status})`));
        return false;
      }
      throw new Error(`call capture failed (HTTP ${response.status})`);
    } catch (error) {
      logStreamFailure("call_capture", error);
      try { await this.schedule(30, "retryCallCapture", {}); }
      catch (scheduleError) { logStreamFailure("call_capture_retry_schedule", scheduleError); }
      return false;
    } finally {
      this.callCaptureInFlight = false;
    }
  }

  async retryCallCapture() {
    await this.persistCallCapture();
  }

  private async openStt(conn: Connection) {
    if (!this.transcriptionPermitted) throw new Error("transcription consent has not been persisted");
    const socket = await openNova3WebSocket(this.env);
    socket.binaryType = "arraybuffer";
    socket.accept();
    this.stt = socket;
    const generation = ++this.socketGeneration;

    socket.addEventListener("message", (message) => {
      if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
      this.sttMessageQueue = this.sttMessageQueue
        .then(async () => {
          if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
          await this.handleSttMessage(conn, message.data, generation);
        })
        .catch((error) => {
          if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
          logStreamFailure("stt_message", error);
          return this.fallback(conn);
        });
    });

    socket.addEventListener("close", () => {
      if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
      this.socketGeneration++;
      if (this.stt === socket) this.stt = undefined;
      if (!this.ending) void this.fallback(conn);
    });

    socket.addEventListener("error", () => {
      if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
      this.socketGeneration++;
      if (this.stt === socket) this.stt = undefined;
      closeSocketSafely(socket);
      logStreamFailure("stt_socket", new Error("Nova-3 WebSocket error"));
      if (!this.ending) void this.fallback(conn);
    });
  }

  private async handleSttMessage(conn: Connection, data: unknown, generation: number) {
    if (!this.transcriptionPermitted) return;
    const result = await parseNova3Message(data);
    if (!result || !isCurrentSocketGeneration(this.socketGeneration, generation)) return;

    if (
      isNova3SpeechStarted(result) &&
      this.state.speaking &&
      Date.now() - this.speakStartedAt >= BARGE_IN_GUARD_MS
    ) {
      conn.send(JSON.stringify({ event: "clear", streamSid: this.state.streamSid }));
      this.playbackAcks.cancelAll();
      this.setState({ ...this.state, speaking: false });
    }

    const completed = getCompletedTranscript(result);
    if (!completed || !this.finalTranscriptDeduplicator.shouldAccept(completed)) return;

    // Serialize LLM/TTS turns independently of provider event parsing so SpeechStarted
    // events can still interrupt audio while a previous response is being generated.
    this.utteranceQueue = this.utteranceQueue
      .then(async () => {
        if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
        await this.handleUtterance(conn, completed.text, completed.language);
      })
      .catch((error) => {
        if (!isCurrentSocketGeneration(this.socketGeneration, generation)) return;
        logStreamFailure("stt_turn", error);
        return this.fallback(conn);
      });
  }

  private async handleUtterance(conn: Connection, text: string, _detectedLanguage: VoiceLanguage) {
    const language = this.callLanguage();
    const turns = this.state.turns ?? 0;
    if (!this.transcriptionPermitted || this.ending || turns >= 100) return;
    this.history.push({ role: "user", content: text });
    this.saveTranscript("user", text);
    const turnIndex = (this.state.voiceTurnIndex ?? 0) + 1;
    this.setState({ ...this.state, turns: turns + 1, voiceTurnIndex: turnIndex });

    // Booking decisions are made by the tenant-scoped backend scheduler, never
    // by the generic LLM. The backend requires both persisted consent and the
    // idempotent call/contact/lead capture record before it will process turns.
    const captureReady = await this.persistCallCapture();
    if (captureReady && this.transcriptionPermitted && this.state.callerPhone &&
        this.state.callSid && this.state.tenantId && this.state.businessId) {
      const booking = await processVoiceBookingTurn({
        apiUrl: this.env.PLATFORM_API_URL,
        apiKey: this.env.PLATFORM_API_KEY,
        tenantId: this.state.tenantId,
        businessId: this.state.businessId,
        callSid: this.state.callSid,
        callerPhone: this.state.callerPhone,
        turnIndex,
        utterance: text,
        language,
      });
      if (booking === null) {
        // A timeout can happen after the backend commits a booking turn. Do not
        // let the generic LLM imply that no booking exists or invent availability.
        const unavailable = language === "es"
          ? "No pude verificar el resultado de su solicitud. No confirmaré un horario sin comprobar la agenda. Pediré al equipo que se comunique con usted."
          : language === "fr"
            ? "Je n’ai pas pu vérifier le résultat de votre demande. Je ne confirmerai aucun horaire sans consulter le calendrier. Je demanderai à l’équipe de vous recontacter."
            : "I could not verify the result of that request. I will not confirm a time without checking the schedule. Please ask the team to follow up with you.";
        this.history.push({ role: "assistant", content: unavailable });
        this.saveTranscript("assistant", unavailable);
        await this.say(conn, unavailable, language);
        return;
      }
      if (booking.handled && booking.responseText) {
        this.history.push({ role: "assistant", content: booking.responseText });
        this.saveTranscript("assistant", booking.responseText);
        await this.say(conn, booking.responseText, language);
        return;
      }
    }

    const response = await this.env.AI.run(
      LLM_MODEL as keyof AiModels,
      {
        messages: [{ role: "system", content: SYSTEM_PROMPTS[language] ?? SYSTEM_PROMPTS.en }, ...this.history.slice(-20)],
        max_tokens: 180,
        temperature: 0.2,
      } as never,
    ) as { response?: string };
    const reply = response.response?.trim();
    if (!reply) return this.fallback(conn);
    this.history.push({ role: "assistant", content: reply });
    this.saveTranscript("assistant", reply);
    await this.say(conn, reply, language);
  }

  private async say(conn: Connection, text: string, _language: VoiceLanguage = "en"): Promise<boolean> {
    if (this.ending || !this.state.streamSid) return false;
    let sent = false;
    let pendingPlaybackMark: string | undefined;
    this.speakStartedAt = Date.now();
    this.setState({ ...this.state, speaking: true });
    try {
      const ttsConfig = getVoiceTtsConfig(this.callLanguage());
      let audio: Response;
      if (ttsConfig.mode === "workers-ai") {
        audio = await this.env.AI.run(
          ttsConfig.model as keyof AiModels,
          { text, speaker: ttsConfig.speaker, encoding: "mulaw", container: "none", sample_rate: 8000 } as never,
          { returnRawResponse: true } as never,
        ) as unknown as Response;
      } else {
        const generated = await this.env.AI.run(
          ttsConfig.model as keyof AiModels,
          { text, language: ttsConfig.language, voice_id: ttsConfig.voiceId, output_format: ttsConfig.outputFormat } as never,
        ) as { result?: { audio?: unknown } };
        audio = await fetchGeneratedTtsAudio(generated?.result?.audio);
      }
      const reader = audio.body?.getReader();
      if (!reader) throw new Error("Workers AI TTS returned no audio body");
      while (this.state.speaking && !this.ending) {
        const { done, value } = await reader.read();
        if (done) break;
        // Twilio Media Streams expects outbound audio payloads in small Î¼-law chunks.
        for (let offset = 0; offset < value.length && this.state.speaking; offset += 160) {
          const frame = value.subarray(offset, Math.min(offset + 160, value.length));
          conn.send(JSON.stringify({
            event: "media", streamSid: this.state.streamSid,
            media: { payload: encodeBase64(frame) },
          }));
        }
      }
      reader.releaseLock();
      if (!this.state.speaking || this.ending) return false;
      const playback = this.playbackAcks.register();
      pendingPlaybackMark = playback.name;
      conn.send(JSON.stringify({
        event: "mark", streamSid: this.state.streamSid,
        mark: { name: playback.name },
      }));
      sent = await playback.completion;
    } catch (e) {
      if (pendingPlaybackMark) this.playbackAcks.cancel(pendingPlaybackMark);
      logStreamFailure("tts", e);
      await this.fallback(conn);
    } finally {
      this.setState({ ...this.state, speaking: false });
    }
    return sent && !this.ending;
  }

  private async fallback(conn: Connection) {
    if (this.ending || this.fallbackStarted || !this.state.callSid) return;
    this.fallbackStarted = true;
    this.playbackAcks.cancelAll();

    const accountSid = this.env.TWILIO_ACCOUNT_SID;
    if (accountSid && this.env.TWILIO_AUTH_TOKEN) {
      try {
        await redirectCallToFallback({
          accountSid,
          callSid: this.state.callSid,
          authToken: this.env.TWILIO_AUTH_TOKEN,
          language: this.callLanguage(),
        });
        console.warn(JSON.stringify({ event: "voice_twiml_fallback_started" }));
        closeSocketSafely(this.stt);
        this.stt = undefined;
        return;
      } catch (error) {
        logStreamFailure("twiml_fallback", error);
      }
    } else {
      console.warn(JSON.stringify({ event: "voice_twiml_fallback_unconfigured" }));
    }

    // Best-effort stream clear if REST fallback is unavailable; do not claim caller audio was restored.
    if (this.state.streamSid) {
      try { conn.send(JSON.stringify({ event: "clear", streamSid: this.state.streamSid })); }
      catch { /* stream may already be closed */ }
    }
  }

  private saveTranscript(role: string, text: string) {
    if (!mayPersistTranscript(this.transcriptionPermitted)) return;
    this.sql`INSERT INTO transcript (role, text, ts) VALUES (${role}, ${text.slice(0, 4000)}, ${Date.now()})`;
  }

  // Scheduled from finalization so deletion occurs 30 days after the call, not only
  // when a later call happens to touch this Durable Object.
  async purgeTranscript() {
    this.sql`DELETE FROM transcript`;
  }

  async hangup() {
    await this.finalizeCall();
  }

  private async finalizeCall() {
    if (this.ending) return;
    if (this.consentPending && !this.transcriptionPermitted && !this.consentDecisionInFlight) {
      await this.persistConsent("unanswered");
      this.consentPending = false;
    }
    this.ending = true;
    this.playbackAcks.cancelAll();
    this.finalized = true;
    this.socketGeneration++;

    await cancelHangupSchedule(
      this.state.hangupScheduleId,
      (id) => this.cancelSchedule(id),
      (error) => logStreamFailure("hangup_schedule_cancel", error),
    );
    await cancelHangupSchedule(
      this.state.consentTimeoutScheduleId,
      (id) => this.cancelSchedule(id),
      (error) => logStreamFailure("consent_timeout_cancel", error),
    );

    const socket = this.stt;
    this.stt = undefined;
    closeSocketSafely(socket);

    if (this.transcriptionPermitted) {
      try {
        await this.schedule(TRANSCRIPT_RETENTION_SECONDS, "purgeTranscript", {});
      } catch (error) {
        logStreamFailure("transcript_retention_schedule", error);
        this.sql`DELETE FROM transcript`;
      }
    } else {
      this.sql`DELETE FROM transcript`;
    }
    await this.persistCallCapture();
  }
}

function decodeBase64(value: string): Uint8Array {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function encodeBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, Math.min(i + 0x8000, bytes.length)));
  }
  return btoa(binary);
}
