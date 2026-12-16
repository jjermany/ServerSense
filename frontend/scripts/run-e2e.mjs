import { spawnSync } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const frontendRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repositoryRoot = resolve(frontendRoot, "..");
const imageName = "serversense:e2e";
// First-run setup is one-time, so each attempt needs its own container and volume.
const maxAttempts = process.env.CI ? 2 : 1;

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: repositoryRoot,
    encoding: "utf8",
    ...options,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(
      `${command} ${args.join(" ")} failed with exit code ${result.status}`,
    );
  }
  return result.stdout?.trim() ?? "";
}

async function waitForHealth(baseUrl) {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(`${baseUrl}/api/health`);
      if (response.ok) return;
    } catch {
      // The container is still starting.
    }
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 500));
  }
  throw new Error(`ServerSense did not become healthy at ${baseUrl}`);
}

async function runAttempt(attempt) {
  const containerName = `serversense-e2e-${process.pid}-${Date.now()}-${attempt}`;
  const configVolume = `${containerName}-config`;
  let volumeCreated = false;
  try {
    run("docker", ["volume", "create", configVolume]);
    volumeCreated = true;
    run("docker", [
      "run",
      "--rm",
      "-d",
      "--name",
      containerName,
      "-p",
      "127.0.0.1::8080",
      "-e",
      "SERVERSENSE_SECRET_KEY=e2e-only-secret-key-00000000000000000000000000000000",
      "-v",
      `${configVolume}:/config`,
      imageName,
    ]);

    const publishedPort = run("docker", ["port", containerName, "8080/tcp"]);
    const portMatch = publishedPort.match(/:(\d+)$/m);
    if (!portMatch) throw new Error(`Unable to parse Docker port: ${publishedPort}`);
    const baseUrl = `http://127.0.0.1:${portMatch[1]}`;
    await waitForHealth(baseUrl);

    const playwrightCli = join(
      frontendRoot,
      "node_modules",
      "@playwright",
      "test",
      "cli.js",
    );
    const output = `test-results/attempt-${attempt}`;
    run(process.execPath, [playwrightCli, "test", "--output", output], {
      cwd: frontendRoot,
      env: { ...process.env, SERVERSENSE_E2E_BASE_URL: baseUrl },
      stdio: "inherit",
    });
  } finally {
    spawnSync("docker", ["stop", containerName], { stdio: "ignore" });
    if (volumeCreated) {
      spawnSync("docker", ["volume", "rm", "-f", configVolume], {
        stdio: "ignore",
      });
    }
  }
}

const buildAttempts = process.env.CI ? 4 : 1;
for (let attempt = 1; ; attempt += 1) {
  try {
    run("docker", ["build", "--build-arg", "VERSION=e2e", "-t", imageName, "."], {
      stdio: "inherit",
    });
    break;
  } catch (error) {
    if (attempt >= buildAttempts) throw error;
    console.warn(
      `Docker image build attempt ${attempt} failed (${error.message}). Retrying.`,
    );
    spawnSync("sleep", [String(attempt * 8)], { stdio: "ignore" });
  }
}
for (let attempt = 1; ; attempt += 1) {
  try {
    await runAttempt(attempt);
    if (attempt > 1) console.warn(`Browser test passed on attempt ${attempt}; the earlier failure was intermittent.`);
    break;
  } catch (error) {
    if (attempt >= maxAttempts) throw error;
    console.warn(`Browser test attempt ${attempt} failed (${error.message}). Retrying with a fresh installation.`);
  }
}
