/**
 * Cloudflare Workers API proxy for MoneyPrinterTurbo.
 *
 * Hono edge proxy with bearer auth. Upstream URL and bearer token are provided
 * via Worker secrets / vars — never commit real credentials.
 */

import { Hono } from "hono";
import { cors } from "hono/cors";

type Bindings = {
  MPT_UPSTREAM_URL: string;
  PROXY_BEARER_TOKEN: string;
  ALLOWED_ORIGINS?: string;
};

const app = new Hono<{ Bindings: Bindings }>();

app.use("*", async (c, next) => {
  const allowed = (c.env.ALLOWED_ORIGINS || "*")
    .split(",")
    .map((value) => value.trim())
    .filter(Boolean);
  return cors({
    origin: allowed.includes("*") ? "*" : allowed,
    allowMethods: ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allowHeaders: ["Authorization", "Content-Type", "X-Request-ID"],
  })(c, next);
});

function extractBearer(headerValue: string | undefined): string | null {
  if (!headerValue) return null;
  const match = headerValue.match(/^Bearer\s+(.+)$/i);
  return match ? match[1].trim() : null;
}

app.get("/health", (c) =>
  c.json({
    status: "ok",
    service: "mpt-api-proxy",
    upstream_configured: Boolean(c.env.MPT_UPSTREAM_URL),
  }),
);

app.all("/api/*", async (c) => {
  const expected = c.env.PROXY_BEARER_TOKEN;
  if (!expected) {
    return c.json({ status: 500, message: "proxy misconfigured: missing PROXY_BEARER_TOKEN" }, 500);
  }

  const provided = extractBearer(c.req.header("Authorization"));
  if (!provided || provided !== expected) {
    return c.json({ status: 401, message: "unauthorized" }, 401);
  }

  const upstreamBase = (c.env.MPT_UPSTREAM_URL || "").replace(/\/$/, "");
  if (!upstreamBase) {
    return c.json({ status: 500, message: "proxy misconfigured: missing MPT_UPSTREAM_URL" }, 500);
  }

  const url = new URL(c.req.url);
  const target = `${upstreamBase}${url.pathname}${url.search}`;

  const headers = new Headers(c.req.raw.headers);
  headers.delete("host");
  // Do not forward the edge bearer token to the origin.
  headers.delete("authorization");

  const init: RequestInit = {
    method: c.req.method,
    headers,
    redirect: "manual",
  };

  if (c.req.method !== "GET" && c.req.method !== "HEAD") {
    init.body = await c.req.arrayBuffer();
  }

  const upstream = await fetch(target, init);
  const responseHeaders = new Headers(upstream.headers);
  responseHeaders.set("x-mpt-proxy", "cloudflare-workers");

  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
});

app.notFound((c) => c.json({ status: 404, message: "not found" }, 404));

export default app;
