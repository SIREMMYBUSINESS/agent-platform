import { MarketingHome } from "../seo-content";

export function meta() {
  const base = (import.meta.env.VITE_SITE_URL || "").replace(/\/+$/, "");
  return [
    { title: "AI Receptionist & Business Agents | Agent Platform" },
    { name: "description", content: "Turn enquiries into clear next steps with AI receptionist, appointment scheduling, customer service, and sales outreach workflows configured around your business." },
    { property: "og:type", content: "website" },
    { property: "og:title", content: "AI Receptionist & Business Agents | Agent Platform" },
    { property: "og:description", content: "Turn enquiries into clear next steps with AI receptionist, appointment scheduling, customer service, and sales outreach workflows configured around your business." },
    { name: "twitter:card", content: "summary" },
    ...(base ? [{ tagName: "link", rel: "canonical", href: base + "/" }] : []),
  ];
}

export default function MarketingRoute() {
  return <MarketingHome />;
}
