import assert from "node:assert/strict";
import http from "node:http";
import net from "node:net";
import { after, before, test } from "node:test";

import { CookieJar, SHELL_PATH, SIGN_OUT_PATH, createPreviewProxy } from "./proxy.mjs";

const listen = (server) => new Promise((r) => server.listen(0, "127.0.0.1", () => r(server.address().port)));
let flask, metro, proxy, port;

// fetch does not let us set Host and Sec-Fetch-*, so requests go through http.
function ask(path, { method = "GET", headers = {}, body } = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, path, method, headers: { host: `localhost:${port}`, ...headers } }, (res) => {
      let text = "";
      res.on("data", (c) => (text += c)).on("end", () => resolve({ status: res.statusCode, headers: res.headers, text }));
    });
    req.on("error", reject).end(body);
  });
}

before(async () => {
  flask = http.createServer((req, res) => {
    if (req.url === "/api/mobile/login") res.setHeader("set-cookie", "session=abc; Path=/; HttpOnly; SameSite=Lax");
    if (req.url === "/api/mobile/logout") res.setHeader("set-cookie", "session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=/");
    res.setHeader("content-type", "application/json");
    if (req.url === "/api/slow") {
      res.setHeader("set-cookie", "session=stale; Path=/");
      return setTimeout(() => res.end("{}"), 100);
    }
    res.end(JSON.stringify({ from: "flask", url: req.url, cookie: req.headers.cookie || "" }));
  });
  metro = http.createServer((req, res) => {
    const html = (req.headers.accept || "").includes("text/html");
    res.setHeader("content-type", html ? "text/html" : "application/javascript");
    res.end(html ? "<html><head><title>app</title></head></html>" : `metro cookie=${req.headers.cookie || ""}`);
  });
  metro.on("upgrade", (req, socket) => socket.end(`HTTP/1.1 101 Switching Protocols\r\nx-origin: ${req.headers.origin}\r\n\r\n`));
  const [flaskPort, metroPort] = [await listen(flask), await listen(metro)];
  // The proxy checks its own port in Host, so find a free one beforehand.
  const probe = net.createServer();
  port = await listen(probe);
  await new Promise((r) => probe.close(r));
  proxy = createPreviewProxy({ port, metroPort, flaskPort });
  await new Promise((r) => proxy.listen(port, "127.0.0.1", r));
});
after(() => [flask, metro, proxy].forEach((s) => s.close()));

const page = { accept: "text/html", "sec-fetch-site": "same-origin" };

test("data goes to Flask, screens and the bundle go to Expo", async () => {
  for (const path of ["/api/mobile/session", "/work_orders/api/work_orders/1?x=1", "/attachments/api/5/download"]) {
    assert.match((await ask(path)).text, /"from":"flask"/, path);
  }
  const count = await ask("/parts/stocktakes/7/count", { method: "POST", headers: { accept: "application/json" } });
  assert.match(count.text, /"from":"flask"/);
  assert.match((await ask("/parts", { headers: page })).text, /<title>app/);
  assert.match((await ask("/node_modules/expo-router/entry.bundle?platform=web")).text, /^metro/);
});

test("app pages get the preview script, first in head", async () => {
  const { text } = await ask("/work-orders", { headers: page });
  assert.match(text, /<head><script>[\s\S]*roobico\.baseUrl[\s\S]*<\/script><title>/);
});

test("'/' is the preview page from the address bar and the app from a frame", async () => {
  const typed = await ask("/", { headers: { accept: "text/html", "sec-fetch-site": "none" } });
  assert.equal(typed.status, 302);
  assert.equal(typed.headers.location, SHELL_PATH);
  assert.match((await ask("/", { headers: page })).text, /<title>app/);
  assert.match((await ask(SHELL_PATH)).text, /iPhone/);
});

test("the proxy keeps the session: the browser never sees it, other localhost cookies never leave", async () => {
  const foreign = { cookie: "session=web-version" };
  assert.match((await ask("/api/x", { headers: foreign })).text, /"cookie":""/);
  const login = await ask("/api/mobile/login", { method: "POST", headers: foreign });
  assert.equal(login.headers["set-cookie"], undefined);
  assert.match((await ask("/api/x", { headers: foreign })).text, /"cookie":"session=abc"/);
  assert.equal((await ask("/a.bundle", { headers: foreign })).text, "metro cookie=");
  await ask("/api/mobile/logout", { method: "POST" });
  assert.match((await ask("/api/x")).text, /"cookie":""/);
});

test("Switch account drops the session, but only from our own page", async () => {
  await ask("/api/mobile/login", { method: "POST" });
  assert.equal((await ask(SIGN_OUT_PATH, { method: "POST", headers: { "sec-fetch-site": "cross-site" } })).status, 403);
  assert.equal((await ask(SIGN_OUT_PATH)).status, 405);
  assert.match((await ask("/api/x")).text, /"cookie":"session=abc"/);
  assert.equal((await ask(SIGN_OUT_PATH, { method: "POST" })).status, 204);
  assert.match((await ask("/api/x")).text, /"cookie":""/);
});

test("a response to a request sent before sign-out does not bring the session back", async () => {
  await ask("/api/mobile/login", { method: "POST" });
  const slow = ask("/api/slow");
  await new Promise((r) => setTimeout(r, 30));
  await ask(SIGN_OUT_PATH, { method: "POST" });
  await slow;
  assert.match((await ask("/api/x")).text, /"cookie":""/);
});

test("another site cannot use the preview session", async () => {
  assert.equal((await ask("/api/x", { headers: { host: `evil.test:${port}` } })).status, 403);
  assert.equal((await ask("/api/x", { headers: { origin: "https://evil.test" } })).status, 403);
  assert.equal((await ask("/api/x", { headers: { "sec-fetch-site": "cross-site" } })).status, 403);
  // Another localhost port is a foreign page too.
  assert.equal((await ask("/api/x", { headers: { "sec-fetch-site": "same-site" } })).status, 403);
  assert.equal((await ask("/api/x", { headers: { origin: `http://localhost:${port}`, "sec-fetch-site": "same-origin" } })).status, 200);
});

test("the live update WebSocket reaches Expo with Expo's own Origin", async () => {
  const handshake = (origin) =>
    new Promise((resolve) => {
      let text = "";
      const socket = net.connect(port, "127.0.0.1", () =>
        socket.write(`GET /hot HTTP/1.1\r\nHost: localhost:${port}\r\nOrigin: ${origin}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n`)
      );
      socket.on("data", (c) => (text += c)).on("close", () => resolve(text));
    });
  assert.match(await handshake(`http://localhost:${port}`), /101[\s\S]*x-origin: http:\/\/localhost:/);
  assert.match(await handshake("https://evil.test"), /^HTTP\/1\.1 403/);
});

test("with the server down the app gets a readable JSON error", async () => {
  const probe = net.createServer();
  const own = await listen(probe);
  await new Promise((r) => probe.close(r));
  const dead = createPreviewProxy({ port: own, metroPort: 1, flaskPort: 2 });
  await new Promise((r) => dead.listen(own, "127.0.0.1", r));
  const res = await fetch(`http://127.0.0.1:${own}/api/x`);
  dead.close();
  assert.equal(res.status, 502);
  assert.match((await res.json()).message, /Roobico server is not answering/);
});

test("CookieJar: a value with '=' and several cookies", () => {
  const jar = new CookieJar();
  jar.store(["a=x=y==; Path=/", "b=2"]);
  assert.equal(jar.header(), "a=x=y==; b=2");
  jar.store("b=; Expires=Thu, 01 Jan 1970 00:00:00 GMT");
  assert.equal(jar.header(), "a=x=y==");
});
