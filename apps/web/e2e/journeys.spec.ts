import { expect, Page, test } from "@playwright/test";

const PASSWORD = process.env.QF_DEMO_PASSWORD ?? "demo-password";

async function login(page: Page, user: string) {
  await page.goto("/");
  await page.getByLabel("Demo user").selectOption(user);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
}

test("successful ingestion reaches a processed receipt with a pinned model", async ({ page }) => {
  await login(page, "engineer");
  await page.getByRole("link", { name: "Live workflow" }).click();
  await page.getByRole("button", { name: "Submit" }).click();
  const receipt = page.locator(".receipt");
  await expect(receipt).toContainText("Receipt");
  await expect(receipt).toContainText(/v\d+/);
  await expect(page.locator("table").first()).toContainText("processed", { timeout: 20_000 });
});

test("validation failure is actionable and nothing is accepted", async ({ page }) => {
  await login(page, "engineer");
  await page.getByRole("link", { name: "Live workflow" }).click();
  await page.getByLabel("Extra feature keys (JSON, to test rejection)").fill('{"machine_failure": 1}');
  await page.getByRole("button", { name: "Submit" }).click();
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("INVALID_INPUT");
  await expect(alert).toContainText("machine_failure");
  await expect(page.locator(".receipt")).toHaveCount(0);
});

test("viewer sees data but cannot submit or propose", async ({ page }) => {
  await login(page, "viewer");
  await page.getByRole("link", { name: "Live workflow" }).click();
  await expect(page.getByText("Viewers can watch receipts but cannot submit events.")).toBeVisible();
  await page.getByRole("link", { name: "Releases" }).click();
  await expect(page.getByRole("heading", { name: "Propose a change" })).toHaveCount(0);
});

test("model comparison shows counts, gates and limitations", async ({ page }) => {
  await login(page, "engineer");
  await page.getByRole("link", { name: "Models" }).click();
  await expect(page.getByText("Compare (validation split only)")).toBeVisible();
  await expect(page.getByText("sample_sufficiency").first()).toBeVisible();
  await expect(page.getByText("Limitations").first()).toBeVisible();
});
