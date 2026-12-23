/**
 * npm run preview: the app in phone and tablet frames, right in the browser.
 *
 * Starts the Roobico server (run.py) and Expo unless they already run, and the
 * proxy on top of them. Ctrl+C stops only what this script has started.
 * Instructions: mobile/README.md.
 */
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { SHELL_PATH, createPreviewProxy } from "./proxy.mjs";

const MOBILE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const ROOT = path.dirname(MOBILE);
const WINDOWS = process.platform === "win32";
const PORT = Number(process.env.PREVIEW_PORT || 7777);
const FLASK_PORT = Number(process.env.PREVIEW_FLASK_PORT || 5000);
const METRO_PORT = Number(process.env.PREVIEW_METRO_PORT || 8081);

const children = [];
let stopping = false;

function stop(code) {
  if (stopping) return;
  stopping = true;
  for (const child of children) {
    if (child.exitCode !== null) continue;
    // run.py and Expo start processes of their own: stop the whole tree.
    if (WINDOWS) spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    else {
      try {
        process.kill(-child.pid, "SIGTERM");
      } catch (e) {
        if (e.code !== "ESRCH") console.error(e);
      }
    }
  }
  process.exit(code);
}

function fail(message) {
  console.error(`\n[preview] ${message}\n`);
  stop(1);
}

function run(tag, command, args, options, isNoise = () => false) {
  const child = spawn(command, args, { ...options, stdio: ["ignore", "pipe", "pipe"], detached: !WINDOWS });
  children.push(child);
  for (const stream of [child.stdout, child.stderr]) {
    let tail = "";
    stream.setEncoding("utf8");
    stream.on("data", (text) => {
      const lines = (tail + text).split(/\r?\n/);
      tail = lines.pop();
      for (const line of lines) if (line.trim() && !isNoise(line)) console.log(`[${tag}] ${line}`);
    });
  }
  child.on("error", (e) => fail(`Could not start ${tag}: ${e.message}`));
  child.on("exit", (code) => {
    if (!stopping) fail(`${tag} has stopped (code ${code}). See the [${tag}] lines above for the reason.`);
  });
}

function portBusy(port) {
  return new Promise((resolve) => {
    const socket = net.connect(port, "127.0.0.1");
    socket.once("connect", () => resolve(true) || socket.destroy());
    socket.once("error", () => resolve(false));
  });
}

async function get(url, timeout = 15000) {
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(timeout) });
    return { status: res.status, headers: res.headers, text: await res.text() };
  } catch {
    return null; // not up yet: the caller decides whether to keep waiting
  }
}

async function waitFor(what, check, seconds) {
  const deadline = Date.now() + seconds * 1000;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise((r) => setTimeout(r, 500));
  }
  fail(`${what} did not answer within ${seconds} seconds.`);
}

/** Never run the preview on the production database: port 27018 (see CLAUDE.md). */
function refuseProdDatabase() {
  const envFile = path.join(ROOT, ".env");
  if (!fs.existsSync(envFile)) fail(`${envFile} is missing. The Roobico server cannot start without it.`);
  const line = fs.readFileSync(envFile, "utf8").match(/^\s*MONGO_URI\s*=\s*(.*)$/m);
  const uri = process.env.MONGO_URI || (line ? line[1] : "");
  if (/:27018\b/.test(uri)) fail("MONGO_URI points to port 27018, which is production. The preview works only with the dev database (27017).");
}

async function healthy() {
  const res = await get(`http://127.0.0.1:${FLASK_PORT}/healthz`);
  return res?.status === 200 && /"ok":\s*true/.test(res.text);
}

async function startFlask() {
  if (await portBusy(FLASK_PORT)) {
    if (!(await healthy())) fail(`Port ${FLASK_PORT} is in use, but /healthz does not answer "ok": it is another program, or a Roobico server that cannot reach the database.`);
    console.log(`[preview] The Roobico server already runs on :${FLASK_PORT}, using it.`);
    return;
  }
  const bin = WINDOWS ? "Scripts/python.exe" : "bin/python";
  const python = ["venv", ".venv"].map((dir) => path.join(ROOT, dir, bin)).find((file) => fs.existsSync(file));
  if (!python) fail(`Python not found: there is no venv or .venv in ${ROOT}.`);
  console.log("[preview] Starting the Roobico server…");
  run("server", python, ["run.py"], {
    cwd: ROOT,
    env: { ...process.env, HOST: "127.0.0.1", PORT: String(FLASK_PORT), PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" },
  }, (line) => /HTTP\/1\.\d" [23]\d\d /.test(line)); // successful requests are noise
  await waitFor("The Roobico server", healthy, 90);
}

async function startMetro() {
  const status = () => get(`http://127.0.0.1:${METRO_PORT}/status`);
  if (await portBusy(METRO_PORT)) {
    const res = await status();
    if (!res?.text.includes("packager-status:running")) fail(`Port ${METRO_PORT} is used by another program. Close it or set PREVIEW_METRO_PORT.`);
    const project = decodeURI(res.headers.get("x-react-native-project-root") || "");
    if (project && path.resolve(project).toLowerCase() !== MOBILE.toLowerCase()) fail(`Port ${METRO_PORT} is used by Expo of another project: ${project}`);
    console.log(`[preview] Expo already runs on :${METRO_PORT}, using it.`);
    return;
  }
  const cli = path.join(MOBILE, "node_modules/expo/bin/cli");
  if (!fs.existsSync(cli)) fail("Dependencies are not installed. Run this in the mobile folder: npm install");
  console.log("[preview] Starting Expo…");
  run("expo", process.execPath, [cli, "start", "--localhost", "--port", String(METRO_PORT)], { cwd: MOBILE, env: process.env });
  await waitFor("Expo", async () => (await status())?.text.includes("packager-status:running"), 120);
}

// SIGHUP: the terminal window was closed. SIGBREAK: Ctrl+Break on Windows.
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP", ...(WINDOWS ? ["SIGBREAK"] : [])]) process.on(signal, () => stop(0));

if (await portBusy(PORT)) fail(`Port ${PORT} is in use. The preview is probably running already: http://localhost:${PORT}. To use another port, set PREVIEW_PORT.`);
refuseProdDatabase();
await Promise.all([startFlask(), startMetro()]);

createPreviewProxy({ port: PORT, metroPort: METRO_PORT, flaskPort: FLASK_PORT })
  .on("error", (e) => fail(`The proxy did not start: ${e.message}`))
  .listen(PORT, "127.0.0.1", () => {
    console.log(`
  Preview is ready:  http://localhost:${PORT}${SHELL_PATH}

  VS Code:  Ctrl+Shift+P → "Simple Browser: Show" → paste the address
  Chrome:   just open the address
  Stop:     Ctrl+C
`);
  });
