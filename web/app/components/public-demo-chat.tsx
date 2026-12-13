import { useState } from "react";

type Turn = { role: "visitor" | "assistant"; body: string };

export function PublicDemoChat() {
  const enabled = import.meta.env.VITE_PUBLIC_DEMO_CHAT_ENABLED === "true";
  const apiBase = (import.meta.env.VITE_PUBLIC_DEMO_API_URL || "").replace(/\/+$/, "");
  const [conversationId, setConversationId] = useState("");
  const [token, setToken] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (!enabled || !apiBase) return null;

  async function send() {
    const value = message.trim();
    if (!value || busy || value.length > 2000) return;
    setBusy(true);
    setError("");
    try {
      let id = conversationId;
      let bearer = token;
      if (!id || !bearer) {
        const started = await fetch(`${apiBase}/public-demo/sessions`, { method: "POST" });
        if (!started.ok) throw new Error("The demo is not available right now.");
        const session = await started.json() as { conversation_id: string; visitor_token: string };
        id = session.conversation_id;
        bearer = session.visitor_token;
        setConversationId(id);
        setToken(bearer);
      }
      const response = await fetch(`${apiBase}/public-demo/sessions/${encodeURIComponent(id)}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${bearer}` },
        body: JSON.stringify({ message: value }),
      });
      if (!response.ok) throw new Error(response.status === 429 ? "Please wait a moment before sending another message." : "The demo session has expired or is unavailable.");
      const result = await response.json() as { reply: string; reply_source: string };
      setTurns((previous) => [...previous, { role: "visitor", body: value }, { role: "assistant", body: result.reply }]);
      setMessage("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to send this message.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="public-demo-chat" aria-labelledby="public-demo-chat-title">
      <div className="public-demo-chat-heading">
        <div><p className="ap-kicker">TRY THE INTERACTION</p><h2 id="public-demo-chat-title">Explore a <em>scripted demo.</em></h2></div>
        <span className="public-demo-label">Demo replies</span>
      </div>
      <p className="public-demo-disclaimer">This is an illustrative conversation using scripted replies. It is not connected to a live business, booking system, pricing, or integrations.</p>
      <div className="public-demo-thread" aria-live="polite">
        {turns.length === 0 ? <p className="public-demo-empty">Ask how an example enquiry or team follow-up flow works.</p> : turns.map((turn, index) => <p className={`public-demo-turn ${turn.role}`} key={index}><strong>{turn.role === "visitor" ? "You" : "Demo replies"}</strong>{turn.body}</p>)}
      </div>
      <form className="public-demo-form" onSubmit={(event) => { event.preventDefault(); void send(); }}>
        <label className="sr-only" htmlFor="public-demo-message">Your message</label>
        <input id="public-demo-message" value={message} maxLength={2000} onChange={(event) => setMessage(event.target.value)} placeholder="Ask about the illustrative demo flow…" disabled={busy} />
        <button type="submit" disabled={busy || !message.trim()}>{busy ? "Sending…" : "Send"}</button>
      </form>
      {error ? <p className="public-demo-error" role="alert">{error}</p> : null}
      <small className="public-demo-footnote">Messages are stored temporarily for this demo session. Do not enter personal or sensitive information.</small>
    </section>
  );
}
