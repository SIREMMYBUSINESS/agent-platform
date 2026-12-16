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
            deploy: {
              restartPolicyType: "NEVER",
            },
          }),
        ]
      : [];

  return project(ctx.projectName, { resources });
});
