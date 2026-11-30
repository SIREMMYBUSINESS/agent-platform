export interface PlaybackMark {
  name: string;
  completion: Promise<boolean>;
}

interface PendingPlaybackMark {
  resolve: (played: boolean) => void;
  timeout: ReturnType<typeof setTimeout>;
}

/**
 * Tracks Twilio bidirectional Media Streams playback acknowledgements.
 * A matching mark means the queued audio played; cancellation means it was
 * interrupted/cleared. Missing acknowledgements fail closed on timeout.
 */
export class TwilioPlaybackAcks {
  private readonly pending = new Map<string, PendingPlaybackMark>();

  constructor(private readonly timeoutMs = 30_000) {
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
      throw new RangeError("timeoutMs must be a positive finite number");
    }
  }

  register(): PlaybackMark {
    const name = `voice-playback-${crypto.randomUUID()}`;
    let resolve!: (played: boolean) => void;
    const completion = new Promise<boolean>((resolvePromise, rejectPromise) => {
      resolve = resolvePromise;
      const timeout = setTimeout(() => {
        this.pending.delete(name);
        rejectPromise(new Error("Twilio playback mark timed out"));
      }, this.timeoutMs);
      this.pending.set(name, { resolve, timeout });
    });
    return { name, completion };
  }

  acknowledge(name: string): boolean {
    const pending = this.pending.get(name);
    if (!pending) return false;
    clearTimeout(pending.timeout);
    this.pending.delete(name);
    pending.resolve(true);
    return true;
  }

  cancel(name: string): boolean {
    const pending = this.pending.get(name);
    if (!pending) return false;
    clearTimeout(pending.timeout);
    this.pending.delete(name);
    pending.resolve(false);
    return true;
  }

  cancelAll(): void {
    for (const name of [...this.pending.keys()]) this.cancel(name);
  }
}
