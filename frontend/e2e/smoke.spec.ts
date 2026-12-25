import { request as httpRequest } from "node:http";

import { expect, test, type BrowserContext, type Page } from "@playwright/test";

/**
 * One visit to a freshly seeded demo stack, through its only published port. The tests share one
 * signed-in page and run in order; the last one locks this address out of signing in for a minute.
 */
test.describe.configure({ mode: "serial" });

const EMAIL = "demo@retrivex.local";
const PASSWORD = process.env.E2E_DEMO_PASSWORD ?? "retrivex-demo";
const PROJECT = "Acme demo";
const PIPELINE = "Acme question answering";
const SWEEP = "Semantic, keyword and hybrid";
const QUESTION = "What is the refund policy?";
/** Above the 10 MB at which Next's proxy would cut a body that went through it. */
const UPLOAD_BYTES = 11 * 1024 * 1024;

let context: BrowserContext;
let page: Page;

test.beforeAll(async ({ browser }) => {
  context = await browser.newContext();
  page = await context.newPage();
});

test.afterAll(async () => {
  await context.close();
});

test("signs in to the demo account", async () => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
});

test("shows the seeded project and answers a query", async () => {
  await page.goto("/projects");
  await page.getByRole("link", { name: PROJECT, exact: true }).click();
  const files = page.getByRole("table", { name: "Files" });
  await expect(files.getByText("Ready", { exact: true })).toHaveCount(9);

  await page.getByLabel("Question", { exact: true }).fill(QUESTION);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText("Ranking score").first()).toBeVisible();
});

test("shows a document's chunks in the visualizer", async () => {
  const files = page.getByRole("table", { name: "Files" });
  await files.getByRole("link").first().click();
  await expect(page).toHaveURL(/\/visualizer\?documentId=/);
  await expect(page.getByText(/Stored chunks, made with/)).toBeVisible();
});

test("saves the seeded pipeline and runs it", async () => {
  await page.goto("/pipelines");
  await page.getByRole("link", { name: PIPELINE, exact: true }).click();
  const title = page.getByRole("heading", { level: 1 }).getByRole("button");
  await expect(title).toHaveText(PIPELINE);

  const rename = async (name: string) => {
    await title.click();
    await page.getByLabel("Pipeline name").fill(name);
    await page.getByLabel("Pipeline name").press("Enter");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText("No unsaved changes")).toBeVisible();
    await page.reload();
    await expect(title).toHaveText(name);
  };
  await rename(`${PIPELINE} (checked)`);
  await rename(PIPELINE);

  await page.getByLabel("Question", { exact: true }).fill(QUESTION);
  await page.getByRole("button", { name: "Run", exact: true }).click();
  const answer = page.getByRole("region", { name: "Answer" });
  await expect(answer.getByText(/^\d+ citations?$/)).toBeVisible({
    timeout: 60_000,
  });
  await expect(answer.getByText("Not written")).toHaveCount(0);
  await expect(answer.getByText("There is no answer text.")).toHaveCount(0);
});

test("shows the committed results and the seeded benchmark run", async () => {
  await page.goto("/benchmarks");
  await expect(page.getByRole("table").first()).toBeVisible();

  await page.getByRole("tab", { name: "My runs" }).click();
  const runs = page.getByRole("table", { name: "Benchmark runs" });
  await expect(runs.getByText("Completed", { exact: true })).toBeVisible();
  await runs.getByRole("button", { name: SWEEP }).click();
  const selected = page.getByRole("region", { name: "Selected run" });
  await expect(selected.getByRole("table").first()).toBeVisible();
});

test("takes an 11 MB upload whole", async () => {
  const name = "upload-check.txt";
  const line = "A line of plain text for the upload check of the demo stack.\n";
  const buffer = Buffer.alloc(UPLOAD_BYTES, line);

  await page.goto("/projects");
  await page.getByRole("button", { name: "New project" }).click();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByLabel("Name").fill("Upload check");
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}$/);
  const id = new URL(page.url()).pathname.split("/").at(-1)!;

  await page
    .getByLabel("Files to upload")
    .setInputFiles({ name, mimeType: "text/plain", buffer });
  await page.getByRole("button", { name: "Upload files" }).click();
  const files = page.getByRole("table", { name: "Files" });
  await expect(files.getByText("Ready", { exact: true })).toBeVisible({
    timeout: 60_000,
  });

  const listed = await page.request.get(`/api/v1/projects/${id}/documents`);
  const { items } = (await listed.json()) as {
    items: { original_filename: string; file_size_bytes: number }[];
  };
  expect(items).toMatchObject([
    { original_filename: name, file_size_bytes: UPLOAD_BYTES },
  ]);

  const removed = await page.request.delete(`/api/v1/projects/${id}`, {
    headers: { origin: new URL(page.url()).origin },
  });
  expect(removed.status()).toBe(200);
});

test("refuses registration", async ({ page: visitor }) => {
  await visitor.goto("/register");
  await visitor.getByLabel("Email").fill("visitor@example.com");
  await visitor.getByLabel("Password").fill("a-long-enough-password");
  await visitor.getByRole("button", { name: "Create account" }).click();
  await expect(visitor.getByText("Registration is disabled")).toBeVisible();
});

test("refuses a request that names a whole URL", async ({ baseURL }) => {
  const { hostname, port } = new URL(baseURL!);
  const status = await new Promise<number | undefined>((resolve, reject) => {
    httpRequest(
      { hostname, port, path: "http://api:8000/api/v1/health/ready" },
      (response) => {
        response.resume();
        resolve(response.statusCode);
      },
    )
      .on("error", reject)
      .end();
  });
  expect(status).toBe(400);
});

test("throttles sign-in whatever address the client claims", async ({
  request,
  baseURL,
}) => {
  const origin = new URL(baseURL!).origin;
  const statuses: number[] = [];
  // Another email each time, so that only the limit per address can refuse.
  for (let attempt = 1; attempt <= 21; attempt += 1) {
    const response = await request.post("/api/v1/auth/login", {
      headers: { origin, "x-forwarded-for": `203.0.113.${attempt}` },
      data: {
        email: `nobody-${attempt}@example.com`,
        password: "not-the-password",
      },
    });
    statuses.push(response.status());
  }
  expect(statuses[0]).toBe(401);
  expect(statuses.at(-1)).toBe(429);
  expect(new Set(statuses)).toEqual(new Set([401, 429]));
});
