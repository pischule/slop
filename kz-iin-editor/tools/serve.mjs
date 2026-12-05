#!/usr/bin/env node
/**
 * Minimal static file server for the app, so `npm run serve` needs nothing but
 * Node — no extra dependency and no network.
 *
 * Usage:
 *   node tools/serve.mjs            # http://127.0.0.1:8000
 *   node tools/serve.mjs --port 3000 --host 0.0.0.0
 */

import fs from "node:fs";
import fsp from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const root = path.join(repo, "src");

const args = process.argv.slice(2);
const flag = (name) => {
  const index = args.indexOf(`--${name}`);
  return index >= 0 ? args[index + 1] : undefined;
};

const port = Number(flag("port") ?? process.env.PORT ?? 8000);
const host = flag("host") ?? "127.0.0.1";

const MIME = new Map(
  Object.entries({
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".bcmap": "application/octet-stream",
  }),
);

const send = (response, status, body, headers = {}) => {
  response.writeHead(status, { "content-type": "text/plain; charset=utf-8", ...headers });
  response.end(body);
};

const server = http.createServer(async (request, response) => {
  if (request.method !== "GET" && request.method !== "HEAD") {
    send(response, 405, "Method Not Allowed", { allow: "GET, HEAD" });
    return;
  }

  try {
    const url = new URL(request.url, `http://${request.headers.host ?? "localhost"}`);
    let pathname = decodeURIComponent(url.pathname);
    if (pathname.endsWith("/")) pathname += "index.html";

    const target = path.join(root, pathname);
    if (target !== root && !target.startsWith(root + path.sep)) {
      send(response, 403, "Forbidden");
      return;
    }

    const stats = await fsp.stat(target).catch(() => null);
    if (!stats?.isFile()) {
      send(response, 404, `Not found: ${pathname}`);
      return;
    }

    response.writeHead(200, {
      "content-type": MIME.get(path.extname(target).toLowerCase()) ?? "application/octet-stream",
      "content-length": stats.size,
      "cache-control": "no-cache",
    });

    if (request.method === "HEAD") {
      response.end();
      return;
    }
    fs.createReadStream(target).pipe(response);
  } catch (error) {
    console.error(error);
    send(response, 500, "Internal Server Error");
  }
});

server.listen(port, host, () => {
  console.log(`PDF filler → http://${host}:${port}`);
});

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    server.close(() => process.exit(0));
  });
}
