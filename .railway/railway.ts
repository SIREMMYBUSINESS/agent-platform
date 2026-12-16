import { defineRailway, github, project, service } from "railway/iac";

export const partial = "agent-platform-production-preflight";

export default defineRailway((ctx) => {
  // This partial owns only the isolated preflight service in the Railway
  // production environment. It must not manage the live API/worker or Postgres.
  const resources =
    ctx.environment === "deployment"
      ? [
          service("agent-platform-production-preflight", {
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
          }),
        ]
      : [];

  return project(ctx.projectName, { resources });
});
