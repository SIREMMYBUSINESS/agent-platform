import { MarketingHome } from "../seo-content";

export function meta() {
  const base = (import.meta.env.VITE_SITE_URL || "").replace(/\/+$/, "");
  return [
    { title: "AI Receptionist & Business Agents | Agent Platform" },
    { name: "description", content: "Turn enquiries into clear next steps with AI receptionist, appointment scheduling, customer service, and sales outreach workflows configured around your business." },
    { property: "og:type", content: "website" },
    { property: "og:title", content: "AI Receptionist & Business Agents | Agent Platform" },
    { property: "og:description", content: "Turn enquiries into clear next steps with AI receptionist, appointment scheduling, customer service, and sales outreach workflows configured around your business." },
    { name: "twitter:card", content: "summary_large_image" },
    ...(base ? [
      { tagName: "link", rel: "canonical", href: base + "/" },
      { property: "og:url", content: base + "/" },
      { property: "og:image", content: new URL("/og-image.png", base).toString() },
      { property: "og:image:type", content: "image/png" },
      { property: "og:image:width", content: "1200" },
      { property: "og:image:height", content: "630" },
      { property: "og:image:alt", content: "Agent Platform — AI agents for customer conversations, lead capture, appointments and business growth" },
      { name: "twitter:image", content: new URL("/og-image.png", base).toString() },
    ] : []),
  ];
}

export default function MarketingRoute() {
  return <MarketingHome />;
}
