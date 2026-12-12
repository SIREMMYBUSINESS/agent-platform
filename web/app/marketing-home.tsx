export function MarketingHome() {
  const base = (import.meta.env.VITE_SITE_URL || "").replace(/\/+$/, "");
  const demoUrl = import.meta.env.VITE_DEMO_BOOKING_URL || "";
  const homeSchema = {
    "@context": "https://schema.org",
    "@graph": [
      { "@type": "Organization", name: "Agent Platform", ...(base ? { url: base } : {}) },
      { "@type": "WebSite", name: "Agent Platform", ...(base ? { url: base } : {}) },
      {
        "@type": "SoftwareApplication",
        name: "Agent Platform",
        applicationCategory: "BusinessApplication",
        operatingSystem: "Web",
        description: "A configurable AI agent platform for customer conversations, lead capture, appointment workflows, team availability, and business follow-up.",
        ...(base ? { url: base } : {}),
      },
    ],
  };
  const structuredData = JSON.stringify(homeSchema).replace(/</g, "\\u003c");
  const solutions = [
    { number: "01", title: "AI receptionist", tag: "VOICE & INTAKE", copy: "Give callers a consistent first response, collect the details your team needs, and route conversations when a person should take over.", href: "/ai-receptionist/", action: "Explore receptionist" },
    { number: "02", title: "Appointment workflows", tag: "SCHEDULING", copy: "Capture service and timing preferences, work from configured business hours, and connect calendar providers where enabled.", href: "/ai-appointment-scheduling/", action: "Explore scheduling" },
    { number: "03", title: "Customer service", tag: "CONVERSATION HANDLING", copy: "Shape first-line answers around approved information, preserve enquiry context, and make staff escalation clear.", href: "/ai-customer-service/", action: "Explore customer service" },
    { number: "04", title: "Sales follow-up", tag: "LEADS & OUTREACH", copy: "Organize lead follow-up with consent, suppression, provider-readiness, and delivery controls in the workflow.", href: "/ai-sales-outreach/", action: "Explore sales workflows" },
  ];
  const capabilities = [
    ["Voice and messaging", "Keep customer enquiries and follow-ups moving across configured voice and SMS workflows."],
    ["Lead and contact context", "Keep leads, contacts, and conversation history connected for more informed follow-up."],
    ["Team availability", "Coordinate staff schedules, availability, leave, and appointment workflows."],
    ["Connected business systems", "Use supported provider connections and API integrations; availability depends on provider setup and workspace configuration."],
  ];
  const faqs = [
    ["What does Agent Platform do?", "Agent Platform helps businesses configure AI-assisted customer conversation workflows for reception, lead capture, appointment requests, customer service, and follow-up."],
    ["Can a person take over from an AI agent?", "Yes. Workflows can be configured to escalate conversations to the team when staff involvement is needed."],
    ["Can I connect my existing business tools?", "The platform supports configured provider connections and API-based integration. The exact workflow depends on the providers and permissions enabled for your workspace."],
    ["How do I get started?", "Connect using a provisioned workspace API key, choose a business template, configure your workflow and team, then review readiness checks before bringing it online."],
  ];

  return (
    <main className="marketing-page ap-home">
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredData }} />

      <section className="ap-hero" id="top">
        <div className="ap-hero-grid">
          <div className="ap-hero-copy">
            <p className="ap-kicker"><span className="ap-kicker-dot" /> THE BUSINESS CONVERSATION PLATFORM</p>
            <h1>Every conversation deserves a <em>better next step.</em></h1>
            <p className="ap-hero-lede">Bring configurable AI-assisted conversations, customer context, appointments, and team workflows together—so enquiries can move into organized next steps.</p>
            <div className="ap-hero-actions">
              <a className="ap-button ap-button-primary" href="/login?returnTo=%2Fonboarding">Get started <span aria-hidden="true">↗</span></a>
              <a className="ap-button ap-button-quiet" href="#platform">Explore the platform <span aria-hidden="true">↓</span></a>
            </div>
            <div className="ap-hero-footnote"><span className="ap-check">✓</span> Configure your workflow. Review readiness. Launch when you're ready.</div>
          </div>

          <div className="ap-hero-art" aria-label="Illustration of connected AI agent workflows">
            <div className="ap-art-glow" />
            <div className="ap-art-orbit ap-art-orbit-one" />
            <div className="ap-art-orbit ap-art-orbit-two" />
            <div className="ap-art-center">
              <div className="ap-agent-mark"><span /><span /><span /></div>
              <strong>Agent Platform</strong>
              <small>CONNECTED INTELLIGENCE</small>
            </div>
            <div className="ap-float-card ap-float-voice"><span className="ap-mini-icon">◖</span><div><b>Voice agent</b><small>Enquiry received</small></div><i>EXAMPLE</i></div>
            <div className="ap-float-card ap-float-lead"><span className="ap-mini-icon">◎</span><div><b>Lead captured</b><small>Context organized</small></div><i>EXAMPLE</i></div>
            <div className="ap-float-card ap-float-team"><span className="ap-mini-icon">↗</span><div><b>Team handoff</b><small>Human follow-up example</small></div></div>
            <div className="ap-art-caption">ILLUSTRATIVE FLOW <span>·</span> LISTEN <span>·</span> ACT</div>
          </div>
        </div>
        <div className="ap-hero-bottom">
          <span>BUILT FOR CUSTOMER-FACING TEAMS</span>
          <div><span>Reception</span><span>Scheduling</span><span>Customer care</span><span>Sales operations</span></div>
        </div>
      </section>

      <section className="ap-intro-strip" aria-label="Platform summary">
        <p>One connected workspace for the work that happens <strong>around every customer conversation.</strong></p>
        <a href="#how-it-works">See how it works <span aria-hidden="true">→</span></a>
      </section>

      <section className="ap-section ap-platform-section" id="platform">
        <div className="ap-section-heading">
          <div><p className="ap-kicker">THE PLATFORM</p><h2>One platform.<br /><em>Four ways to move work forward.</em></h2></div>
          <p>Start with the workflow your business needs today. Connect the pieces as your operation grows.</p>
        </div>
        <div className="ap-solution-grid">
          {solutions.map((item) => (
            <a className="ap-solution-card" href={item.href} key={item.number}>
              <div className="ap-card-top"><span>{item.number}</span><span className="ap-card-arrow">↗</span></div>
              <p className="ap-card-tag">{item.tag}</p>
              <h3>{item.title}</h3>
              <p className="ap-card-copy">{item.copy}</p>
              <strong>{item.action} <span aria-hidden="true">→</span></strong>
            </a>
          ))}
        </div>
      </section>

      <section className="ap-workflow-section" id="how-it-works">
        <div className="ap-workflow-copy">
          <p className="ap-kicker">HOW IT WORKS</p>
          <h2>From first hello<br />to <em>what happens next.</em></h2>
          <p>Good automation is more than an answer. It understands the request, keeps useful context, and helps the right person or process take the next step.</p>
          <a className="ap-inline-link" href="/onboarding">Explore business setup <span aria-hidden="true">↗</span></a>
        </div>
        <div className="ap-flow">
          <div className="ap-flow-line" />
          <article className="ap-flow-step"><span className="ap-flow-number">01</span><div className="ap-flow-icon">⌁</div><div><h3>Connect</h3><p>Connect supported customer channels and configure the business workflow.</p></div><span className="ap-flow-status">CHANNELS</span></article>
          <article className="ap-flow-step"><span className="ap-flow-number">02</span><div className="ap-flow-icon">✳</div><div><h3>Understand</h3><p>Capture the enquiry, structured details, and conversation context.</p></div><span className="ap-flow-status">CONTEXT</span></article>
          <article className="ap-flow-step"><span className="ap-flow-number">03</span><div className="ap-flow-icon">↗</div><div><h3>Coordinate</h3><p>Move to an appointment, follow-up, or the right team member.</p></div><span className="ap-flow-status">ACTION</span></article>
          <article className="ap-flow-step"><span className="ap-flow-number">04</span><div className="ap-flow-icon">◎</div><div><h3>Improve</h3><p>Review conversation outcomes and operational history to inform workflow improvements.</p></div><span className="ap-flow-status">REVIEW</span></article>
        </div>
      </section>

      <section className="ap-section ap-workspace-section" id="workspace">
        <div className="ap-section-heading">
          <div><p className="ap-kicker">THE WORKSPACE</p><h2>See the whole picture.<br /><em>Keep the details connected.</em></h2></div>
          <p>Give your team one place to work with leads, conversations, appointments, and staff availability.</p>
        </div>
        <div className="ap-workspace-preview">
          <div className="ap-preview-sidebar">
            <div className="ap-preview-brand"><span className="ap-agent-mark"><span /><span /><span /></span> Agent Platform</div>
            <div className="ap-preview-nav ap-preview-active">▦ <span>Overview</span></div>
            <div className="ap-preview-nav">◉ <span>Leads</span></div>
            <div className="ap-preview-nav">☷ <span>Conversations</span></div>
            <div className="ap-preview-nav">▤ <span>Availability</span></div>
            <div className="ap-preview-sidebar-note">WORKSPACE</div>
          </div>
          <div className="ap-preview-main">
            <div className="ap-preview-toolbar"><div><small>WORKSPACE OVERVIEW</small><h3>Your operations, in view.</h3></div><span className="ap-preview-date">ILLUSTRATIVE WORKSPACE VIEW</span></div>
            <div className="ap-preview-metrics">
              <div><small>LEADS</small><b>Lead pipeline</b><span>Capture & organize enquiries</span></div>
              <div><small>CONVERSATIONS</small><b>Customer context</b><span>Review recent interactions</span></div>
              <div><small>APPOINTMENTS</small><b>Team calendar</b><span>Coordinate service requests</span></div>
            </div>
            <div className="ap-preview-lower">
              <div className="ap-preview-panel"><div className="ap-preview-panel-head"><b>Conversation flow</b><span>ILLUSTRATIVE</span></div><div className="ap-preview-conversation"><i>AI</i><p><b>First response</b><small>Understand the customer's request</small></p><span>01</span></div><div className="ap-preview-conversation"><i>↗</i><p><b>Team follow-up</b><small>Keep the context with the handoff</small></p><span>02</span></div><div className="ap-preview-conversation"><i>✓</i><p><b>Next action</b><small>Appointment or follow-up workflow</small></p><span>03</span></div></div>
              <div className="ap-preview-sidepanel"><div className="ap-preview-panel-head"><b>Readiness checklist</b><span>EXAMPLE</span></div><div className="ap-readiness-ring"><span>CHECKS</span></div><p>Example checklist only. Review actual provider connections, staff availability, and workspace readiness before go-live.</p></div>
            </div>
          </div>
        </div>
        <p className="ap-preview-disclaimer">Illustrative product layout. Workspace data and available modules depend on your configuration and permissions.</p>
      </section>

      <section className="ap-section ap-capabilities-section" id="capabilities">
        <div className="ap-section-heading">
          <div><p className="ap-kicker">CONNECTED CAPABILITIES</p><h2>More than a voice.<br /><em>A connected way of working.</em></h2></div>
          <p>Bring customer communication and the operational work behind it into a clearer flow.</p>
        </div>
        <div className="ap-capability-grid">
          {capabilities.map(([title, copy], index) => <article className="ap-capability" key={title}><span>0{index + 1}</span><div><h3>{title}</h3><p>{copy}</p></div><b aria-hidden="true">↗</b></article>)}
        </div>
      </section>

      <section className="ap-industries-section">
        <div><p className="ap-kicker">FLEXIBLE BY DESIGN</p><h2>Built around your<br /><em>business workflow.</em></h2></div>
        <p>Configure business-specific intake, services, hours, team details, and follow-up. Available workflows depend on the features and providers enabled for your workspace.</p>
        <div className="ap-industry-tags"><span>Healthcare</span><span>Professional services</span><span>Real estate</span><span>Hospitality</span><span>Customer support</span><span>Sales teams</span></div>
      </section>

      <section className="ap-faq-section" id="faq">
        <div className="ap-section-heading"><div><p className="ap-kicker">GOOD TO KNOW</p><h2>Questions, <em>answered.</em></h2></div><p>Clear expectations help you launch the right workflow with confidence.</p></div>
        <div className="ap-faq-list">
          {faqs.map(([question, answer]) => <details className="ap-faq-item" key={question}><summary>{question}<span aria-hidden="true">+</span></summary><p>{answer}</p></details>)}
        </div>
      </section>

      <section className="ap-final-cta" id="contact">
        <div className="ap-cta-orb" />
        <div><p className="ap-kicker">YOUR NEXT CONVERSATION STARTS HERE</p><h2>Make every enquiry<br /><em>count for something.</em></h2><p>Configure your first business workflow and give your team a more connected way to respond, coordinate, and follow through.</p></div>
        <div className="ap-cta-actions">
          <a className="ap-button ap-button-light" href={demoUrl || "/login?returnTo=%2Fonboarding"}>{demoUrl ? "Book a product demo" : "Get started with API key"} <span aria-hidden="true">↗</span></a>
          <a className="ap-cta-secondary" href="/ai-receptionist/">Explore AI solutions</a>
        </div>
      </section>

      <footer className="ap-footer">
        <a className="ap-footer-brand" href="#top"><span className="ap-agent-mark"><span /><span /><span /></span> Agent Platform</a>
        <p>Intelligent workflows. Better business conversations.</p>
        <div><a href="#platform">Platform</a><a href="#workspace">Workspace</a><a href="#faq">FAQs</a><a href="/login">Sign in</a></div>
        <small>© {new Date().getFullYear()} Agent Platform. All rights reserved.</small>
      </footer>
    </main>
  );
}
