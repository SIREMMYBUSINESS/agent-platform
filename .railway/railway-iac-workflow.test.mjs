import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const manifest = JSON.parse(
  readFileSync(new URL("./package.json", import.meta.url), "utf8"),
);
const workflow = readFileSync(
  new URL("../.github/workflows/railway-credential-verification.yml", import.meta.url),
  "utf8",
);

test("Railway IaC SDK remains pinned in the repository manifest", () => {
  assert.equal(manifest.dependencies?.railway, "3.23.1");
});

test("credential verification installs the repository-pinned SDK before the IaC action", () => {
  const install = workflow.indexOf("- name: Install pinned Railway IaC SDK dependencies");
  const resolve = workflow.indexOf("- name: Verify Railway IaC SDK dependency resolution");
  const action = workflow.indexOf("uses: railwayapp/config@v1");

  assert.notEqual(install, -1, "SDK installation step must exist");
  assert.notEqual(resolve, -1, "SDK resolution check must exist");
  assert.notEqual(action, -1, "IaC action must exist");
  assert.ok(install < resolve && resolve < action, "install and resolution must precede the IaC action");
  assert.match(workflow, /npm install --prefix \.railway --ignore-scripts --no-package-lock --no-audit --no-fund/);
  assert.match(workflow, /npm ls railway --depth=0/);
  assert.match(workflow, /import\.meta\.resolve\("railway\/iac"\)/);
  assert.match(workflow, /package-manager: none/);
});

test("IaC action remains review-only and uses the separate project token", () => {
  assert.match(workflow, /command: plan/);
  assert.match(workflow, /railway-token: \$\{\{ secrets\.RAILWAY_PROJECT_TOKEN \}\}/);
  assert.match(workflow, /confirm-destructive: "false"/);
  assert.match(workflow, /RAILWAY_API_TOKEN: \$\{\{ secrets\.RAILWAY_TOKEN \}\}/);
});
