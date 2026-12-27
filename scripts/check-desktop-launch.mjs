// SOLUSDEV-342: launch the BUILT desktop app over and over and fail if any
// launch does not show its window, report its key hook, and quit when asked.
//
//   pnpm --filter @solus/desktop check:launch     (builds, then runs this)
//   node scripts/check-desktop-launch.mjs [--launches 20] [--parallel 4]
//                                         [--no-signals] [--allow-no-hook]
//
// uiohook-napi's start() waits on a condition variable without re-checking it, so
// a signal that interrupts the wait (a child process exiting sends SIGCHLD) used
// to deadlock Electron main before the window existed. Each launch is therefore
// sent SIGCHLD continuously while it boots, which made the old build hang every
// time instead of now and then. SIGCHLD is ignored by default, so it is harmless.
//
// Every launch gets its own profile and HOME: it never touches the developer's
// ~/.solus, their running Solus, or its single-instance lock. On macOS the
// terminal running this needs Accessibility, or the hook is never started
// (--allow-no-hook then checks the window and the quit only).
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const APP_DIR = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../apps/desktop",
);
const BOOT_LIMIT_MS = 10_000;
const QUIT_LIMIT_MS = 8_000;
const SIGNAL_EVERY_MS = 2;
const POLL_MS = 50;

/** What an interrupted check must still clean up. */
const cleanups = new Set();
for (const signal of ["SIGINT", "SIGTERM"])
  process.once(signal, () => {
    cleanups.forEach((cleanup) => cleanup());
    process.exit(1);
  });

/** Poll until `probe` returns something truthy; null once `limitMs` is over. */
async function until(probe, limitMs) {
  const end = Date.now() + limitMs;
  while (Date.now() < end) {
    const value = await probe().catch(() => null);
    if (value) return value;
    await sleep(POLL_MS);
  }
  return null;
}

/** The main window's DevTools socket, once Electron main has created it. */
async function mainWindowSocket(profile) {
  const port = readFileSync(join(profile, "DevToolsActivePort"), "utf8").split(
    "\n",
  )[0];
  // Main answers this, so a hung main never does: without a limit the check hangs too.
  const response = await fetch(`http://127.0.0.1:${port}/json/list`, {
    signal: AbortSignal.timeout(1_000),
  });
  const targets = await response.json();
  return targets.find(
    (t) => t.type === "page" && t.url.endsWith("/renderer/index.html"),
  )?.webSocketDebuggerUrl;
}

/** Evaluate in the renderer; goes through main's IPC, so it proves main is alive. */
function evaluate(socketUrl, expression) {
  return new Promise((done, fail) => {
    const socket = new WebSocket(socketUrl);
    const timer = setTimeout(() => finish(fail, new Error("no answer")), 2_000);
    const finish = (settle, value) => {
      clearTimeout(timer);
      socket.close();
      settle(value);
    };
    socket.onerror = () => finish(fail, new Error("socket error"));
    socket.onmessage = (event) =>
      finish(done, JSON.parse(event.data).result?.result?.value);
    socket.onopen = () =>
      socket.send(
        JSON.stringify({
          id: 1,
          method: "Runtime.evaluate",
          params: { expression, awaitPromise: true, returnByValue: true },
        }),
      );
  });
}

async function launch(electron, options) {
  const home = mkdtempSync(join(tmpdir(), "solus-launch-"));
  const profile = join(home, "profile");
  const env = { ...process.env, HOME: home };
  for (const name of [
    "ELECTRON_RUN_AS_NODE",
    "ELECTRON_RENDERER_URL",
    "SOLUS_COMPANION_DEV_CMD",
  ])
    delete env[name];
  const startedAt = Date.now();
  const app = spawn(
    electron,
    [APP_DIR, `--user-data-dir=${profile}`, "--remote-debugging-port=0"],
    { env, stdio: "ignore" },
  );
  let exited = false;
  const exit = new Promise((done) =>
    app.once("exit", (code, signal) => {
      exited = true;
      done(signal ?? `code ${code}`);
    }),
  );
  const cleanup = () => {
    if (!exited) app.kill("SIGKILL");
    rmSync(home, {
      recursive: true,
      force: true,
      maxRetries: 5,
      retryDelay: 100,
    });
  };
  cleanups.add(cleanup);
  const signals = options.signals
    ? setInterval(() => app.kill("SIGCHLD"), SIGNAL_EVERY_MS)
    : undefined;
  try {
    const socket = await until(() => mainWindowSocket(profile), BOOT_LIMIT_MS);
    if (!socket)
      return {
        failure: exited ? "exited during boot" : "no window (main is hung)",
      };
    let hook;
    const settled = await until(async () => {
      const state = await evaluate(socket, "window.solus.sol.getState()");
      hook = state?.hotkeys?.hook;
      if (hook?.status === "available") return true;
      const refused =
        hook &&
        hook.status !== "unknown" &&
        !hook.message.includes("not responding");
      return options.allowNoHook && refused;
    }, BOOT_LIMIT_MS);
    if (!settled)
      return {
        failure: `key hook ${hook?.status ?? "unknown"}: ${hook?.message ?? "no status"}`,
      };
    const readyMs = Date.now() - startedAt;
    clearInterval(signals);
    app.kill("SIGTERM"); // Electron turns this into app.quit()
    const quit = await Promise.race([exit, sleep(QUIT_LIMIT_MS, false)]);
    if (!quit) return { failure: "did not quit" };
    return quit === "code 0"
      ? { readyMs, hook: hook.status }
      : { failure: `quit ended with ${quit}` };
  } finally {
    clearInterval(signals);
    if (!exited) {
      app.kill("SIGKILL");
      await exit;
    }
    cleanup();
    cleanups.delete(cleanup);
  }
}

async function main() {
  const { values } = parseArgs({
    options: {
      launches: { type: "string", default: "20" },
      parallel: { type: "string", default: "4" },
      "no-signals": { type: "boolean", default: false },
      "allow-no-hook": { type: "boolean", default: false },
    },
  });
  const launches = Number(values.launches);
  const parallel = Number(values.parallel);
  if (!(launches > 0) || !(parallel > 0))
    throw new Error("--launches and --parallel must be > 0");
  if (!existsSync(join(APP_DIR, "out/main/index.js")))
    throw new Error("build first: pnpm --filter @solus/desktop check:launch");
  const electron = createRequire(join(APP_DIR, "package.json"))("electron");
  const options = {
    signals: !values["no-signals"] && process.platform !== "win32",
    allowNoHook: values["allow-no-hook"],
  };

  let next = 0;
  let failures = 0;
  const worker = async () => {
    while (next < launches) {
      const n = ++next;
      const result = await launch(electron, options);
      if (result.failure) failures += 1;
      process.stdout.write(
        `launch ${n}: ${result.failure ? `FAIL ${result.failure}` : `ok, hook ${result.hook}, ${result.readyMs} ms`}\n`,
      );
    }
  };
  await Promise.all(Array.from({ length: parallel }, worker));
  process.stdout.write(`${launches - failures}/${launches} launches ok\n`);
  process.exitCode = failures ? 1 : 0;
}

await main();
