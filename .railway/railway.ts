import { defineRailway, github, project, service } from "railway/iac";

export const partial = "agent-platform-production-preflight";

export default defineRailway((ctx) => {
  // The IaC action receives a separate project-scoped token so this exact
  // deployment environment is selected without reusing the workspace token.
  const preflight = service("agent-platform-production-preflight", {
    source: github("SIREMMYBUSINESS/agent-platform", {
      branch: "main",
    }),
    build: {
      builder: "DOCKERFILE",
      dockerfilePath: "Dockerfile.preflight",
    },
    start: "python -m app.runtime_entry preflight",
    env: {
      DATABASE_URL: "${{Postgres.DATABASE_URL}}",
      DATABASE_SSL_ROOT_CERT_B64:
        "${{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      WORKSPACE_SESSION_DIGEST_KEY:
        "${{agent-platform.WORKSPACE_SESSION_DIGEST_KEY}}",
      ENVIRONMENT: "production",
      DEPLOYMENT_REGION_ID: "eu-west-1",
      DATABASE_REGION_ID: "eu-west-1",
      TENANT_REGION_ROUTING_ENABLED: "false",
    },
    deploy: {
      restartPolicyType: "NEVER",
    },
  });

  return project(ctx.projectName, { resources: [preflight] });
});
