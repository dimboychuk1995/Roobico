/**
 * Preview proxy: one address for screens (Expo dev server) and data (Flask).
 *
 * Why it has its own cookie jar. The proxy keeps the session cookie, not the
 * browser:
 *  - the VS Code built-in browser shows the page inside a foreign iframe, and
 *    a browser does not send SameSite=Lax cookies there: login would not hold;
 *  - localhost cookies are shared by all ports: signing in here would replace
 *    the web session on localhost:5000, and the other way round.
 * The price: every request to the proxy carries the session, so it accepts
 * only its own Host and only requests from its own page (isTrusted).
 */
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const SHELL_PATH = "/__preview";
export const SIGN_OUT_PATH = "/__preview/sign-out";

/**
 * A data request? Every server endpoint the app calls has /api/ in its path,
 * except /parts/stocktakes/*. Those, and any future exception, are told by the
 * header: request() in src/lib/api.ts always asks for exactly application/json.
 */
export function isApiRequest(req) {
  const pathname = req.url.split("?")[0];
  return /(^|\/)api\//.test(pathname) || req.headers.accept === "application/json";
}

/** Our own Host (against DNS rebinding) and not a request from another site. */
export function isTrusted(req, port) {
  const hosts = [`localhost:${port}`, `127.0.0.1:${port}`];
  if (!hosts.includes(req.headers.host)) return false;
  const { origin } = req.headers;
  if (origin && !hosts.some((h) => origin === `http://${h}`)) return false;
  return true;
}

export class CookieJar {
  #cookies = new Map();
  /** Grows on sign-out, so a late response cannot bring the old session back. */
  epoch = 0;

  store(setCookie, epoch = this.epoch) {
    if (epoch !== this.epoch) return;
    for (const line of [setCookie || []].flat()) {
      const [pair, ...attrs] = line.split(";");
      const eq = pair.indexOf("=");
      if (eq < 1) continue;
      const name = pair.slice(0, eq).trim();
      const value = pair.slice(eq + 1).trim();
      const attr = (key) => attrs.map((a) => a.trim()).find((a) => a.toLowerCase().startsWith(`${key}=`))?.slice(key.length + 1);
      const maxAge = attr("max-age");
      const expires = attr("expires");
      const expired = maxAge !== undefined ? Number(maxAge) <= 0 : expires !== undefined && Date.parse(expires) <= Date.now();
      if (expired) this.#cookies.delete(name);
      else this.#cookies.set(name, value);
    }
  }

  clear() {
    this.epoch += 1;
    this.#cookies.clear();
  }

  header() {
    return [...this.#cookies].map(([name, value]) => `${name}=${value}`).join("; ");
  }
}

function send(res, status, body, type = "text/plain; charset=utf-8", headers = {}) {
  res.writeHead(status, { "content-type": type, "cache-control": "no-store", ...headers });
  res.end(body);
}

export function createPreviewProxy({ port, metroPort, flaskPort }) {
  const jar = new CookieJar();
  const metroOrigin = `localhost:${metroPort}`;

  function forward(req, res, targetPort, headers, onResponse) {
    const up = http.request(
      { host: "127.0.0.1", port: targetPort, path: req.url, method: req.method, headers },
      onResponse
    );
    up.on("error", (e) => {
      if (res.headersSent) return res.destroy();
      // JSON, so the app shows this text and not a generic "bad response".
      const who = targetPort === flaskPort ? "Roobico server" : "Expo";
      const message = `${who} is not answering on port ${targetPort} (${e.code || e.message}).`;
      send(res, 502, JSON.stringify({ ok: false, error: "preview_upstream", message }), "application/json");
    });
    res.on("close", () => up.destroy());
    req.pipe(up);
  }

  function toFlask(req, res) {
    const headers = { ...req.headers, host: `localhost:${flaskPort}` };
    delete headers.origin;
    delete headers.referer;
    delete headers.cookie; // that is the localhost:5000 session, not ours
    const { epoch } = jar;
    const cookie = jar.header();
    if (cookie) headers.cookie = cookie;
    forward(req, res, flaskPort, headers, (ur) => {
      jar.store(ur.headers["set-cookie"], epoch);
      const out = { ...ur.headers };
      delete out["set-cookie"];
      res.writeHead(ur.statusCode, out);
      ur.pipe(res);
    });
  }

  function toMetro(req, res) {
    const headers = { ...req.headers, host: metroOrigin };
    delete headers.cookie;
    if (headers.origin) headers.origin = `http://${metroOrigin}`;
    const wantsHtml = (req.headers.accept || "").includes("text/html");
    if (wantsHtml) headers["accept-encoding"] = "identity"; // a script is inserted into HTML
    forward(req, res, metroPort, headers, (ur) => {
      if (!(ur.headers["content-type"] || "").includes("text/html")) {
        res.writeHead(ur.statusCode, ur.headers);
        ur.pipe(res);
        return;
      }
      const chunks = [];
      ur.on("data", (c) => chunks.push(c));
      ur.on("end", () => {
        const frameJs = fs.readFileSync(path.join(HERE, "frame.js"), "utf8");
        const html = Buffer.concat(chunks)
          .toString("utf8")
          // A function, not a string: the code may contain $ sequences.
          .replace(/<head[^>]*>/i, (head) => `${head}<script>${frameJs}</script>`);
        const out = { ...ur.headers, "cache-control": "no-store" };
        delete out["content-length"];
        delete out["transfer-encoding"];
        delete out.etag;
        res.writeHead(ur.statusCode, out);
        res.end(html);
      });
      ur.on("error", () => res.destroy());
    });
  }

  const server = http.createServer((req, res) => {
    if (!isTrusted(req, port)) return send(res, 403, "Preview accepts requests from its own page only.");
    const pathname = req.url.split("?")[0];
    const site = req.headers["sec-fetch-site"];

    if (pathname === SHELL_PATH) {
      return send(res, 200, fs.readFileSync(path.join(HERE, "shell.html")), "text/html; charset=utf-8");
    }
    if (isApiRequest(req) || pathname === SIGN_OUT_PATH) {
      if (site && site !== "same-origin" && site !== "none") return send(res, 403, "Cross-site request refused.");
      if (pathname !== SIGN_OUT_PATH) return toFlask(req, res);
      // Log out inside the app confirms with Alert.alert, which does nothing
      // on the web, so the preview page has its own way to sign out.
      if (req.method !== "POST") return send(res, 405, "POST only.");
      jar.clear();
      return send(res, 204, "");
    }
    // "/" is both the preview address and the app's home screen. A frame asks
    // for it from our own page (same-origin), a person from the address bar.
    if (pathname === "/" && (req.headers.accept || "").includes("text/html") && site !== "same-origin") {
      return send(res, 302, "", undefined, { location: SHELL_PATH });
    }
    return toMetro(req, res);
  });

  // Live update WebSockets (/hot, /message) go straight to Expo.
  server.on("upgrade", (req, socket, head) => {
    socket.on("error", () => socket.destroy());
    if (!isTrusted(req, port)) return socket.end("HTTP/1.1 403 Forbidden\r\n\r\n");
    const up = net.connect(metroPort, "127.0.0.1", () => {
      const headers = { ...req.headers, host: metroOrigin };
      delete headers.cookie;
      if (headers.origin) headers.origin = `http://${metroOrigin}`;
      const lines = Object.entries(headers).map(([k, v]) => `${k}: ${v}`);
      up.write(`${req.method} ${req.url} HTTP/1.1\r\n${lines.join("\r\n")}\r\n\r\n`);
      if (head.length) up.write(head);
      up.pipe(socket);
      socket.pipe(up);
    });
    up.on("error", () => socket.destroy());
    socket.on("close", () => up.destroy());
  });

  return server;
}
