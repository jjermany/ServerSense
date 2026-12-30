import { expect, test } from "@playwright/test";
import { createHmac } from "node:crypto";
import { readFile } from "node:fs/promises";

function authenticatorCode(secret: string, offset = 0): string {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  const bits = [...secret]
    .map((character) =>
      alphabet.indexOf(character).toString(2).padStart(5, "0"),
    )
    .join("");
  const key = Buffer.from(
    bits.match(/.{8}/g)!.map((byte) => parseInt(byte, 2)),
  );
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000) + offset));
  const digest = createHmac("sha1", key).update(counter).digest();
  const start = digest[digest.length - 1] & 15;
  return String((digest.readUInt32BE(start) & 0x7fffffff) % 1_000_000).padStart(
    6,
    "0",
  );
}

test("fresh installation completes every setup stage and serves the application", async ({
  page,
  request,
}) => {
  const browserErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") browserErrors.push(`${message.text()} (${message.location().url})`);
  });
  page.on("pageerror", (error) => browserErrors.push(error.message));

  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "Welcome to ServerSense" }),
  ).toBeVisible();

  await page.getByRole("button", { name: "Begin setup" }).click();
  await page.getByLabel("Server name", { exact: true }).fill("E2E Tower");
  await page.getByLabel("Username", { exact: true }).fill("e2eadmin");
  await page.getByLabel(/^Password/).fill("e2e-verification-password");
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(
    page.getByRole("heading", { name: "Choose monitoring mode" }),
  ).toBeVisible();
  await expect(page.getByText("FIRST LAUNCH · 3 OF 3")).toBeVisible();
  const preFinishStatus = await request.get("/api/auth/status");
  expect(await preFinishStatus.json()).toEqual({ setup_required: true });

  await page.getByLabel(/Start with demo data/).check();
  await page.getByRole("button", { name: "Finish setup" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expect(
    page.getByText(/realistic simulated Unraid telemetry/),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: /Good (morning|afternoon|evening)\./ }),
  ).toBeVisible();

  const routes = [
    ["Storage", "/storage", "Array capacity"],
    ["Disks", "/disks", "Physical disks"],
    ["Docker", "/docker", "Docker"],
    ["Alerts", "/alerts", "Alerts"],
    ["Ask SENSE", "/sense", "Ask SENSE"],
    ["Settings", "/settings", "Settings"],
  ] as const;
  for (const [link, path, heading] of routes) {
    await page.getByRole("link", { name: link, exact: true }).click();
    await expect(page).toHaveURL(path);
    await expect(
      page.getByRole("heading", { name: heading, exact: true }).first(),
    ).toBeVisible();
  }
  await expect(page.getByRole("heading", { name: "General & monitoring" })).toBeVisible();
  await page.getByRole("link", { name: "Notifications", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Notification delivery" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Media integrations" })).toHaveCount(0);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("link", { name: "Integrations", exact: true }).click();
  await expect(page.getByRole("link", { name: "Integrations", exact: true })).toHaveAttribute("aria-current", "location");
  await expect(page.getByRole("heading", { name: "Media integrations" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.setViewportSize({ width: 1365, height: 1000 });
  await page.getByRole("link", { name: /SENSE AI/ }).click();
  await expect(
    page.getByLabel(/Explain new alerts with SENSE/),
  ).not.toBeChecked();
  // The panel polls this account every few seconds, so the mock must remember a pending
  // sign-in; otherwise a slow run loses the code before the test reads it.
  const pendingLogin = { state: "pending", verification_url: "https://auth.openai.com/codex/device", user_code: "TEST-1234" };
  let login: typeof pendingLogin | null = null;
  await page.route("**/api/settings/ai/codex/**", async (route) => {
    const method = route.request().method();
    if (method === "POST") login = pendingLogin;
    if (method === "DELETE") login = null;
    const body = route.request().url().endsWith("/models")
      ? { models: [{ id: "gpt-5.4" }, { id: "gpt-5.3-codex" }] }
      : method === "POST"
      ? pendingLogin
      : method === "DELETE" ? { ok: true }
      : { signed_in: false, plan: null, login, limits: [], measured_at: "2030-01-01T00:00:00Z" };
    await route.fulfill({ json: body });
  });
  // Provider model details and discovery are mocked so this UI test never reaches a live model server.
  await page.route("**/api/settings/ai/model-info**", async (route) => {
    const url = new URL(route.request().url());
    const primary = url.searchParams.get("target") === "primary";
    await route.fulfill({
      json: {
        model: url.searchParams.get("model"),
        reasoning_options: primary ? ["low", "medium", "high"] : [],
        default_reasoning: primary ? "medium" : null,
        context_length: null,
        context_source: primary ? "provider" : "unknown",
        supports_tools: primary ? true : null,
      },
    });
  });
  await page.route("**/api/settings/ai/models**", async (route) => {
    await route.fulfill({ json: { models: [] } });
  });
  await page.getByRole("combobox", { name: "Provider", exact: true }).selectOption("codex");
  const openAIRow = (name: string) => page.getByRole("button", { name: new RegExp(`^${name}`) }).click();
  await openAIRow("ChatGPT account");
  await expect(page.getByRole("button", { name: "Sign in with ChatGPT" })).toBeVisible();
  await expect(page.locator('input[name="endpoint"][type="url"]')).toHaveCount(0);
  await page.getByRole("button", { name: "Sign in with ChatGPT" }).click();
  await expect(page.getByText("TEST-1234", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Cancel sign-in" }).click();
  await expect(page.getByText("TEST-1234", { exact: true })).toHaveCount(0);
  await openAIRow("Main model");
  await page.getByRole("combobox", { name: "Model", exact: true }).selectOption("gpt-5.4");
  await openAIRow("Fallback model");
  await page.locator('select[name="fallback_provider"]').selectOption("ollama");
  await page.getByLabel("Fallback model", { exact: true }).fill("llama-backup");
  await page.getByLabel("Fallback endpoint").fill("http://ollama.test:11434");
  await expect(page.getByLabel("Fallback context window")).toHaveCount(0);
  await expect(page.locator('input[name="fallback_model"]')).toHaveAttribute("autocomplete", "off");
  await expect(page.locator('input[name="fallback_model"]')).toHaveAttribute("data-1p-ignore", "true");
  const saveAISettings = () => Promise.all([
    page.waitForResponse((response) => response.url().endsWith("/api/settings/ai") && response.request().method() === "PUT"),
    page.getByRole("button", { name: "Save AI settings", exact: true }).click(),
  ]);
  await saveAISettings();
  await expect(page.getByText("AI settings saved securely.")).toBeVisible();
  await openAIRow("Main model");
  // Reasoning appears once the saved model reports reasoning options.
  await page.getByRole("combobox", { name: "Reasoning", exact: true }).selectOption("high");
  await saveAISettings();
  await page.reload();
  await openAIRow("Main model");
  await expect(page.getByRole("combobox", { name: "Model", exact: true })).toHaveValue("gpt-5.4");
  await expect(page.locator('select[name="fallback_provider"]')).toHaveValue("ollama");
  await expect(page.getByRole("combobox", { name: "Reasoning", exact: true })).toHaveValue("high");
  await openAIRow("Fallback model");
  await expect(page.getByLabel("Fallback model", { exact: true })).toHaveValue("llama-backup");
  // With a model configured every SENSE question goes to it; this UI test never signs in
  // to a live account, so switch back to built-in mode to check the no-model answers.
  await openAIRow("Main model");
  await page.getByRole("combobox", { name: "Provider", exact: true }).selectOption("disabled");
  await saveAISettings();
  await page.getByRole("link", { name: "Storage", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Array and pools" }),
  ).toBeVisible();
  await expect(page.getByText("Array", { exact: true })).toBeVisible();
  await expect(page.getByText("cache", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Disks", exact: true }).click();
  const firstDisk = page.locator("#disk-deck-array .disk-line").first();
  await expect(firstDisk).toBeHidden();
  await page.getByRole("button", { name: "Array", exact: true }).click();
  await expect(firstDisk).toBeVisible();

  await page.getByRole("link", { name: "Ask SENSE", exact: true }).click();
  await expect(page.locator('input[name="message"]')).toHaveAttribute("autocomplete", "off");
  await expect(page.locator('input[name="message"]')).toHaveAttribute("data-lpignore", "true");

  await page
    .getByRole("button", { name: "How long until I run out of storage?" })
    .click();
  await expect(page.getByText("Checked storage forecast")).toBeVisible();
  await expect(page.getByText(/ServerSense currently measures/)).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("link", { name: "Storage", exact: true }).click();
  await expect(page).toHaveURL("/storage");
  await expect(
    page.getByRole("heading", { name: "Array capacity" }),
  ).toBeVisible();

  await page.setViewportSize({ width: 1365, height: 1000 });
  await page.goto("/settings#security");
  await expect(page.getByText("Authenticator MFA:")).toContainText("Off");
  await page
    .getByLabel("Current password", { exact: true })
    .fill("e2e-verification-password");
  await page.getByRole("button", { name: "Set up MFA", exact: true }).click();
  const qr = page.getByAltText("Scan this QR code with your authenticator app");
  await expect(qr).toBeVisible();
  await expect
    .poll(() =>
      qr.evaluate((image) => (image as HTMLImageElement).naturalWidth),
    )
    .toBeGreaterThan(0);
  const secret = await page.getByLabel("Manual setup key").inputValue();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("link", { name: "Security", exact: true }).click();
  await expect
    .poll(async () => {
      const heading = await page
        .getByRole("heading", { name: "Account security" })
        .boundingBox();
      const navigation = await page
        .getByRole("complementary", { name: "Settings sections" })
        .boundingBox();
      return Boolean(
        heading && navigation && heading.y >= navigation.y + navigation.height,
      );
    })
    .toBe(true);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page
    .getByLabel("Authenticator code", { exact: true })
    .fill(authenticatorCode(secret));
  await page.getByRole("button", { name: "Verify and enable MFA" }).click();
  const recoverySection = page.getByRole("region", { name: "Recovery codes" });
  await expect(recoverySection).toBeVisible();
  const recoveryCodes = await recoverySection.locator("code").allTextContents();
  expect(recoveryCodes).toHaveLength(10);
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download recovery codes" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("serversense-recovery-codes.txt");
  expect(await readFile((await download.path())!, "utf8")).toContain(
    recoveryCodes[0],
  );
  await page.getByRole("button", { name: "I saved my recovery codes" }).click();
  await page.setViewportSize({ width: 1365, height: 1000 });

  const passwordLogin = async () => {
    await expect(page.locator(".mfa-status")).toBeVisible();
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.getByLabel("Username", { exact: true }).fill("E2EADMIN");
    await page
      .getByLabel("Password", { exact: true })
      .fill("e2e-verification-password");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
  };
  await passwordLogin();
  await expect(
    page.getByRole("heading", { name: "Verify your sign-in" }),
  ).toBeVisible();
  await page
    .getByLabel("Authenticator or recovery code")
    .fill(authenticatorCode(secret, 1));
  await page.getByRole("button", { name: "Verify and sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await passwordLogin();
  await page
    .getByLabel("Authenticator or recovery code")
    .fill(recoveryCodes[0]);
  await page.getByRole("button", { name: "Verify and sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await page.goto("/settings#security");
  await expect(
    page.getByText(/You have 9 recovery codes remaining/),
  ).toBeVisible();
  await page.getByRole("button", { name: "Replace recovery codes" }).click();
  await page
    .getByLabel("Current password", { exact: true })
    .fill("e2e-verification-password");
  await page
    .getByLabel("Authenticator or recovery code")
    .fill(recoveryCodes[1]);
  await page
    .getByRole("button", { name: "Generate new recovery codes" })
    .click();
  await expect(recoverySection).toBeVisible();
  const replacementCodes = await recoverySection
    .locator("code")
    .allTextContents();
  await page.getByRole("button", { name: "I saved my recovery codes" }).click();
  await page.getByRole("button", { name: "Disable MFA", exact: true }).click();
  await page
    .getByLabel("Current password", { exact: true })
    .fill("e2e-verification-password");
  await page
    .getByLabel("Authenticator or recovery code")
    .fill(replacementCodes[0]);
  await page.getByRole("button", { name: "Confirm disable MFA" }).click();
  await expect(page.getByText("Authenticator MFA:")).toContainText("Off");
  await passwordLogin();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  expect(browserErrors).toEqual([]);
});
