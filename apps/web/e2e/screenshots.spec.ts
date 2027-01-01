import { expect, Page, test } from "@playwright/test";

// Captures documentation screenshots from a running, seeded stack (not part of the default e2e run):
//   QF_SCREENSHOTS=1 QF_WEB_URL=http://127.0.0.1:5174 npx playwright test e2e/screenshots.spec.ts
const OUT = process.env.QF_SCREENSHOT_DIR ?? "../../docs/screenshots";
const PASSWORD = process.env.QF_DEMO_PASSWORD ?? "demo-password";
const GRAFANA = process.env.QF_GRAFANA_URL ?? "http://127.0.0.1:13000";
const MLFLOW = process.env.QF_MLFLOW_URL ?? "http://127.0.0.1:5000";

test.skip(!process.env.QF_SCREENSHOTS, "set QF_SCREENSHOTS=1 to capture screenshots");
test.use({ viewport: { width: 1440, height: 900 } });

async function login(page: Page, user: string) {
  await page.goto("/");
  await page.getByLabel("Demo user").selectOption(user);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
}

async function shot(page: Page, name: string) {
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
}

test("application pages", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto("/");
  await page.getByLabel("Demo user").selectOption("admin");
  await shot(page, "01-login");
  await login(page, "admin");
  await shot(page, "02-overview");

  await page.getByRole("link", { name: "Datasets" }).click();
  await expect(page.getByText("Split (")).toBeVisible();
  await shot(page, "03-datasets");

  await page.getByRole("link", { name: "Live workflow" }).click();
  await page.getByRole("button", { name: "Submit" }).click();
  await expect(page.locator(".receipt")).toContainText("processed", { timeout: 20_000 });
  await shot(page, "04-live-receipt");

  await page.getByRole("button", { name: "New event ID" }).click();
  await page.getByLabel("Extra feature keys (JSON, to test rejection)").fill('{"machine_failure": 1}');
  await page.getByRole("button", { name: "Submit" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await shot(page, "05-live-validation-error");

  await page.getByRole("link", { name: "Predictions" }).click();
  await expect(page.locator("tbody tr").first()).toBeVisible();
  await shot(page, "06-predictions");

  await page.getByRole("link", { name: "Models" }).click();
  await expect(page.getByText("sample_sufficiency").first()).toBeVisible();
  await page.locator("details").filter({ hasText: "Limitations" }).first().evaluate((d) => ((d as HTMLDetailsElement).open = true));
  await shot(page, "07-models-comparison");

  await page.getByRole("link", { name: "Releases" }).click();
  await expect(page.getByText("Policy history")).toBeVisible();
  const first = page.locator("details.proposal").first();
  await first.evaluate((d) => ((d as HTMLDetailsElement).open = true));
  await shot(page, "08-releases");

  await page.getByRole("link", { name: "Incidents" }).click();
  await page.locator("tbody tr a").first().click();
  await expect(page.getByText("Observations").first()).toBeVisible({ timeout: 15_000 });
  await shot(page, "09-incident-investigation");

  await page.getByRole("link", { name: "Audit" }).click();
  await expect(page.locator("tbody tr").first()).toBeVisible();
  await shot(page, "10-audit");
});

test("viewer permissions", async ({ page }) => {
  await login(page, "viewer");
  await page.getByRole("link", { name: "Live workflow" }).click();
  await expect(page.getByText("Viewers can watch receipts")).toBeVisible();
  await shot(page, "11-viewer-read-only");
});

test("operator tools: Grafana and MLflow", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto(`${GRAFANA}/login`);
  await page.getByPlaceholder(/email or username/i).fill("admin");
  await page.getByPlaceholder(/password/i).fill(process.env.QF_GRAFANA_PASSWORD ?? "grafana_local");
  await page.getByRole("button", { name: /log in/i }).click();
  await page.waitForURL(/\/($|\?|d\/|home)/, { timeout: 20_000 }).catch(() => undefined);
  await page.setViewportSize({ width: 1440, height: 1700 }); // all panels in view, so none are lazily skipped
  await page.goto(`${GRAFANA}/d/qualityflow-ops/qualityflow-operations?orgId=1&from=now-15m&to=now&kiosk`);
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 30_000 });
  await page.waitForTimeout(8000);
  await page.screenshot({ path: `${OUT}/12-grafana-operations.png`, fullPage: true });

  // MLflow 3 opens experiments in its GenAI view; use the registry and a training run page instead.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${MLFLOW}/#/models`);
  await expect(page.getByText(/qualityflow-demo-plant-hgb/).first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(1500);
  await page.keyboard.press("Escape"); // dismiss MLflow's "new registry UI" promo dialog
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${OUT}/13-mlflow-registry.png`, fullPage: true });
  const runUrl = process.env.QF_MLFLOW_RUN_URL;
  if (runUrl) {
    await page.goto(runUrl);
    await page.waitForTimeout(5000);
    await page.getByRole("button", { name: /close/i }).last().click().catch(() => undefined);
    await page.waitForTimeout(800);
    await page.screenshot({ path: `${OUT}/14-mlflow-run.png`, fullPage: true });
  }

});
