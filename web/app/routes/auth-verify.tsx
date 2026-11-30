import { Form, Link, useNavigation } from "react-router";
import type { Route } from "./+types/auth-verify";
import {
  clearPendingLoginCookie,
  createPendingLoginCookie,
  createWorkspaceSessionCookie,
  readPendingLoginTicket,
} from "../.server/session";

const API_BASE = (import.meta.env.VITE_PLATFORM_API_URL || "").replace(/\/$/, "");
const MAGIC_LINK_PATTERN = /^ml_[A-Za-z0-9_-]{43}$/;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

type Membership = {
  membership_id: string;
  tenant_id: string;
  workspace_label: string;
  role: string;
};

function originMatches(request: Request) {
  const origin = request.headers.get("Origin");
  return !!origin && origin === new URL(request.url).origin;
}
function sameApiOrigin(response: Response) {
  return !response.url || new URL(response.url).origin === new URL(API_BASE).origin;
}

export function meta() {
  return [
    { title: "Verify workspace sign-in | Agent Platform" },
    { name: "robots", content: "noindex, nofollow" },
  ];
}
function privateJson(payload: unknown) {
  return Response.json(payload, {
    headers: {
      "Cache-Control": "private, no-store, max-age=0",
      "Referrer-Policy": "no-referrer",
    },
  });
}

export async function loader({ request, context }: Route.LoaderArgs) {
  const sessionSecret = context.cloudflare.env.SESSION_ENCRYPTION_KEY;
  if (!sessionSecret) {
    return privateJson({ memberships: [] as Membership[], displayName: "", error: "Workspace session encryption is not configured." });
  }
  const token = new URL(request.url).searchParams.get("token") || "";
  if (!MAGIC_LINK_PATTERN.test(token) || !API_BASE) {
    return privateJson({ memberships: [] as Membership[], displayName: "", error: "This sign-in link is invalid or expired. Request a new link." });
  }
  try {
    const response = await fetch(API_BASE + "/auth/magic-link/verify", {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
      redirect: "follow",
    });
    if (!sameApiOrigin(response) || !response.ok) {
      return privateJson({
        memberships: [] as Membership[],
        displayName: "",
        error: response.status === 503
          ? "Workspace sign-in is temporarily unavailable. Try again later."
          : "This sign-in link is invalid, expired, or already used. Request a new link.",
      });
    }
    const payload = await response.json() as {
      login_ticket?: unknown;
      display_name?: unknown;
      memberships?: unknown;
    };
    if (
      typeof payload.login_ticket !== "string"
      || !/^lt_[A-Za-z0-9_-]{43}$/.test(payload.login_ticket)
      || !Array.isArray(payload.memberships)
    ) {
      return privateJson({ memberships: [] as Membership[], displayName: "", error: "The workspace returned an invalid sign-in response." });
    }
    const memberships = payload.memberships.filter((item): item is Membership =>
      !!item && typeof item === "object"
      && typeof (item as Membership).membership_id === "string"
      && UUID_PATTERN.test((item as Membership).membership_id)
      && typeof (item as Membership).tenant_id === "string"
      && typeof (item as Membership).workspace_label === "string"
      && typeof (item as Membership).role === "string"
    );
    if (!memberships.length) {
      return privateJson({ memberships: [], displayName: "", error: "No active workspace membership is available for this account." });
    }
    const headers = new Headers({
      "Cache-Control": "private, no-store, max-age=0",
      "Referrer-Policy": "no-referrer",
      "Set-Cookie": await createPendingLoginCookie(payload.login_ticket, sessionSecret),
    });
    return Response.json({
      memberships,
      displayName: typeof payload.display_name === "string" ? payload.display_name : "",
      error: null as string | null,
    }, { headers });
  } catch {
    return privateJson({ memberships: [] as Membership[], displayName: "", error: "The workspace sign-in service could not be reached. Try again." });
  }
}

export async function action({ request, context }: Route.ActionArgs) {
  if (!originMatches(request)) return privateJson({ error: "Request origin could not be verified." });
  if (!API_BASE) return privateJson({ error: "The staging API URL is not configured." });
  const sessionSecret = context.cloudflare.env.SESSION_ENCRYPTION_KEY;
  if (!sessionSecret) return privateJson({ error: "Workspace session encryption is not configured." });
  const ticket = await readPendingLoginTicket(request, sessionSecret);
  if (!ticket) return privateJson({ error: "Your sign-in verification expired. Request a new email link." });
  const form = await request.formData();
  const membershipId = String(form.get("membership_id") || "");
  if (!UUID_PATTERN.test(membershipId)) return privateJson({ error: "Choose a valid workspace." });

  try {
    const response = await fetch(API_BASE + "/auth/session", {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ login_ticket: ticket, membership_id: membershipId }),
      redirect: "follow",
    });
    if (!sameApiOrigin(response)) return privateJson({ error: "The staging API redirected to an unexpected host." });
    const payload = await response.json().catch(() => ({})) as {
      session_token?: unknown;
      expires_at?: unknown;
    };
    if (!response.ok) {
      return privateJson({
        error: response.status === 401
          ? "Your sign-in ticket expired or was already used. Request a new link."
          : "This workspace membership is no longer available. Contact your workspace owner.",
      });
    }
    if (typeof payload.session_token !== "string" || typeof payload.expires_at !== "string") {
      return privateJson({ error: "The workspace returned an invalid session response." });
    }
    const headers = new Headers({
      Location: "/availability",
      "Cache-Control": "private, no-store, max-age=0",
      "Referrer-Policy": "no-referrer",
    });
    headers.append("Set-Cookie", await createWorkspaceSessionCookie(payload.session_token, sessionSecret, payload.expires_at));
    headers.append("Set-Cookie", clearPendingLoginCookie());
    return new Response(null, { status: 303, headers });
  } catch {
    return privateJson({ error: "The workspace session could not be created. Check API availability and try again." });
  }
}

export default function AuthVerifyRoute({ loaderData, actionData }: Route.ComponentProps) {
  const navigation = useNavigation();
  const busy = navigation.state !== "idle";
  return (
    <main className="workspace-shell">
      <section className="card workspace-credentials auth-verify-card" aria-busy={busy}>
        <p className="eyebrow">Agent Platform · Secure sign-in</p>
        <h1>Choose your workspace</h1>
        {loaderData.displayName && <p className="workspace-description">Welcome, {loaderData.displayName}. Select the workspace you want to open.</p>}
        {loaderData.error ? (
          <>
            <p className="notice error-notice" role="alert">{loaderData.error}</p>
            <Link className="primary-button" to="/login?returnTo=%2Favailability">Request a new sign-in link</Link>
          </>
        ) : (
          <Form method="post" className="key-form">
            <label htmlFor="workspace-membership">Workspace membership</label>
            <select id="workspace-membership" name="membership_id" required defaultValue={loaderData.memberships[0]?.membership_id || ""}>
              {loaderData.memberships.map((membership) => (
                <option key={membership.membership_id} value={membership.membership_id}>
                  {membership.workspace_label || membership.tenant_id} · {membership.role}
                </option>
              ))}
            </select>
            {actionData?.error && <p className="notice error-notice" role="alert">{actionData.error}</p>}
            <button className="primary-button" type="submit" disabled={busy || loaderData.memberships.length === 0}>
              {busy ? "Opening workspace…" : "Continue to staff availability"}
            </button>
            <p className="helper">Your one-time sign-in ticket is held in a short-lived, encrypted HttpOnly cookie. The session token is held in an encrypted HttpOnly cookie and is never exposed to browser JavaScript.</p>
          </Form>
        )}
      </section>
    </main>
  );
}
