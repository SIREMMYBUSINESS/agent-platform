import { MarketingHome } from "../marketing-home";

export function meta() {
  const base = (import.meta.env.VITE_SITE_URL || "").replace(/\/+$/, "");
  return [
    { title: "Agent Platform | AI Agents for Customer Conversations & Business Workflows" },
    { name: "description", content: "Connect AI receptionist, lead capture, appointment workflows, customer service, and business follow-up in one configurable platform." },
    { property: "og:type", content: "website" },
    { property: "og:title", content: "Agent Platform | AI Agents for Business Workflows" },
    { property: "og:description", content: "Turn customer conversations into organized next steps with connected AI agents and business workflows." },
    { name: "twitter:card", content: "summary_large_image" },
    ...(base ? [
      { tagName: "link", rel: "canonical", href: base + "/" },
      { property: "og:url", content: base + "/" },
      { property: "og:image", content: new URL("/og-image.png", base).toString() },
      { property: "og:image:type", content: "image/png" },
      { property: "og:image:width", content: "1200" },
      { property: "og:image:height", content: "630" },
      { property: "og:image:alt", content: "Agent Platform — connected AI agents for customer conversations and business workflows" },
      { name: "twitter:image", content: new URL("/og-image.png", base).toString() },
    ] : []),
  ];
}

export default function MarketingRoute() {
  return <MarketingHome />;
}
