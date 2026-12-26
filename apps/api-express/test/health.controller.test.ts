import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { createHealthHandler } from "../src/controllers/health.controller.js";
import { connectCacheSafely } from "../src/lib/safe-cache.js";

function fakeRes() {
  const res: any = { statusCode: 0, body: undefined };
  res.status = (code: number) => { res.statusCode = code; return res; };
  res.json = (body: unknown) => { res.body = body; return res; };
  return res;
}
const upDb = { query: async () => ({}) };
const downDb = { query: async () => { throw new Error("db down"); } };
const upCache = { ping: async () => "PONG" };
const downCache = { ping: async () => { throw new Error("redis down"); } };

describe("health handler", () => {
  it("healthy when DB and Redis are up", async () => {
    const res = fakeRes();
    await createHealthHandler({ db: upDb, cache: upCache })({} as any, res);
    assert.equal(res.statusCode, 200);
    assert.equal(res.body.status, "healthy");
  });
  it("degraded but ready (200) when Redis is down and DB is up", async () => {
    const res = fakeRes();
    await createHealthHandler({ db: upDb, cache: downCache })({} as any, res);
    assert.equal(res.statusCode, 200);
    assert.equal(res.body.status, "degraded");
    assert.equal(res.body.services.redis, "down");
  });
  it("unhealthy (503) when DB is down", async () => {
    const res = fakeRes();
    await createHealthHandler({ db: downDb, cache: upCache })({} as any, res);
    assert.equal(res.statusCode, 503);
    assert.equal(res.body.status, "unhealthy");
  });
  it("does not hang when Redis ping never responds", async () => {
    const res = fakeRes();
    const hanging = { ping: () => new Promise(() => {}) };
    await createHealthHandler({ db: upDb, cache: hanging, cacheTimeoutMs: 20 })({} as any, res);
    assert.equal(res.statusCode, 200);
    assert.equal(res.body.services.redis, "down");
  });
});

describe("connectCacheSafely", () => {
  const logger = { warn: () => {} };
  it("returns true when Redis connects", async () => {
    assert.equal(await connectCacheSafely({ connect: async () => {} }, logger), true);
  });
  it("returns false instead of throwing when Redis rejects", async () => {
    assert.equal(await connectCacheSafely({ connect: async () => { throw new Error("refused"); } }, logger), false);
  });
  it("returns false within the timeout when Redis hangs", async () => {
    const start = Date.now();
    assert.equal(await connectCacheSafely({ connect: () => new Promise(() => {}) }, logger, 20), false);
    assert.ok(Date.now() - start < 1000);
  });
});