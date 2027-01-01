import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test, type TestContext } from "node:test";
import type { Request, Response as ExpressResponse } from "express";
import { Pool } from "pg";
import { analyzeInfraRequest, approveInfraRequest } from "../src/controllers/infra.controller.js";
import { pool } from "../src/db/pool.js";

const proposal = { raw_request: "Add shade along the path within 6 months", officer_name: "Lee" };

function analysis(location: string) {
  return Response.json({
    success: true,
    parsed_request: { project_type: "road", location_description: location, budget_crores: 2 },
    candidates: [{ rank: 1, design_title: "Trees" }, { rank: 2, design_title: "Canopy" }],
  });
}

function response() {
  return {
    statusCode: 200,
    body: undefined as any,
    status(code: number) { this.statusCode = code; return this; },
    json(value: unknown) { this.body = value; return this; },
  };
}

async function analyze(body: object) {
  const res = response();
  await analyzeInfraRequest({ body } as Request, res as unknown as ExpressResponse);
  return res;
}

test("a failed candidate insert rolls back without deleting earlier proposals", async (t) => {
  const statements: string[] = [];
  const client = {
    async query(sql: string) {
      statements.push(sql.trim().split(/\s+/)[0]);
      if (sql.includes("INSERT INTO decisions.project_candidates")) throw new Error("candidate failed");
      return { rows: [{ id: randomUUID() }] };
    },
    release() { statements.push("release"); },
  };
  t.mock.method(pool, "connect", async () => client);
  t.mock.method(globalThis, "fetch", async () => analysis("Test corridor"));

  await assert.rejects(analyze(proposal), /candidate failed/);
  assert.deepEqual(statements, ["BEGIN", "INSERT", "INSERT", "ROLLBACK", "release"]);
});

test("invalid request IDs are rejected before analysis", async (t) => {
  const ml = t.mock.method(globalThis, "fetch", async () => { throw new Error("unexpected fetch"); });
  await assert.rejects(analyze({ ...proposal, request_id: "bad-id" }), { name: "ZodError" });
  assert.equal(ml.mock.callCount(), 0);
});

test("replays return the saved analysis without contacting the ML service", async (t) => {
  const request_id = randomUUID();
  const row = { ...proposal, id: request_id, officer_email: null, status: "complete" };
  t.mock.method(pool, "query", async (sql: string) => ({
    rows: sql.includes("FROM projects.requests") ? [row] : [],
  }));
  const ml = t.mock.method(globalThis, "fetch", async () => { throw new Error("unexpected fetch"); });

  const retry = { ...proposal, request_id };
  const saved = await analyze(retry);
  assert.equal(saved.statusCode, 200);
  assert.equal(saved.body.request_id, request_id);
  await assert.rejects(analyze({ ...retry, officer_email: "other@example.org" }), { statusCode: 409 });
  await assert.rejects(analyze({ ...retry, raw_request: "Change the deadline" }), { statusCode: 409 });
  assert.equal(ml.mock.callCount(), 0);
});

// Run against a disposable database initialized with both infra/db/init scripts.
const database = process.env.INFRA_TEST_DATABASE_URL;

function setupDatabase(t: TestContext) {
  const db = new Pool({ connectionString: database });
  t.mock.method(pool, "query", db.query.bind(db));
  t.mock.method(pool, "connect", db.connect.bind(db));
  const location = `Test corridor ${randomUUID()}`;
  t.after(async () => {
    try {
      await db.query("DELETE FROM projects.requests WHERE location_description = $1", [location]);
    } finally {
      await db.end();
    }
  });
  const ml = t.mock.method(globalThis, "fetch", async (_url: string, options: RequestInit) => {
    assert.ok(!("request_id" in JSON.parse(String(options.body))));
    return analysis(location);
  });
  return { db, location, ml };
}

async function approve(id: string, body: object) {
  const res = response();
  await approveInfraRequest(
    { params: { id }, body } as unknown as Request,
    res as unknown as ExpressResponse,
  );
  return res;
}

test("only retries of the same proposal reuse its candidates and approval", { skip: !database }, async (t) => {
  const { db, location, ml } = setupDatabase(t);
  const first = await analyze(proposal);
  const other = await analyze({ ...proposal, officer_name: "Ari" });
  const revised = await analyze({ ...proposal, raw_request: "Add shade within 12 months" });
  const unkeyed = await analyze(proposal);
  const keyed = { ...proposal, request_id: randomUUID() };
  const pair = await Promise.all([analyze(keyed), analyze(keyed)]);
  assert.deepEqual(pair.map(res => res.statusCode).sort(), [200, 201]);
  assert.equal(pair[0].body.request_id, keyed.request_id);
  assert.deepEqual(pair[0].body.candidates, pair[1].body.candidates);

  const expected = [first, other, revised, unkeyed, pair[0]]
    .flatMap(res => res.body.candidates.map((c: { id: string }) => c.id)).sort();
  const saved = await db.query(
    `SELECT c.id FROM decisions.project_candidates c
     JOIN projects.requests r ON r.id = c.request_id WHERE r.location_description = $1`,
    [location],
  );
  assert.equal(expected.length, 10);
  assert.deepEqual(saved.rows.map(row => row.id).sort(), expected);

  const candidate = pair[0].body.candidates[0].id;
  await approve(keyed.request_id, { candidate_id: candidate });
  const calls = ml.mock.callCount();
  await assert.rejects(analyze({ ...keyed, officer_name: "Ari" }), { statusCode: 409 });
  const replay = await analyze(keyed);
  assert.equal(replay.statusCode, 200);
  assert.equal(replay.body.status, "approved");
  assert.equal(replay.body.approved_candidate_id, candidate);
  assert.equal(ml.mock.callCount(), calls);
});

test("approval retries keep the original decision and reject a different candidate", { skip: !database }, async (t) => {
  const { db } = setupDatabase(t);
  const { request_id, candidates } = (await analyze(proposal)).body;
  const first = await approve(request_id, { rank: 2, officer_name: "Lee", approval_notes: "Shade" });
  const retry = await approve(request_id, { candidate_id: candidates[1].id, officer_name: "Ari" });
  assert.equal(first.statusCode, 201);
  assert.equal(retry.statusCode, 200);
  assert.deepEqual(retry.body, first.body);
  await assert.rejects(approve(request_id, { rank: 1 }), { statusCode: 409 });
  await assert.rejects(approve(request_id, { candidate_id: randomUUID() }), { statusCode: 404 });

  const saved = await db.query(
    "SELECT candidate_id, officer_name, approval_notes FROM decisions.chosen WHERE request_id = $1",
    [request_id],
  );
  assert.deepEqual(saved.rows, [{ candidate_id: candidates[1].id, officer_name: "Lee", approval_notes: "Shade" }]);
});

test("concurrent approvals of the same candidate return one decision", { skip: !database }, async (t) => {
  const { db } = setupDatabase(t);
  const { request_id, candidates } = (await analyze(proposal)).body;
  const pair = await Promise.all([
    approve(request_id, {}),
    approve(request_id, { candidate_id: candidates[0].id }),
  ]);
  assert.deepEqual(pair.map(res => res.statusCode).sort(), [200, 201]);
  assert.deepEqual(pair[0].body, pair[1].body);

  const saved = await db.query("SELECT id FROM decisions.chosen WHERE request_id = $1", [request_id]);
  assert.deepEqual(saved.rows, [{ id: pair[0].body.data.chosen_id }]);
});

test("concurrent approvals of different candidates produce one conflict", { skip: !database }, async (t) => {
  const { db } = setupDatabase(t);
  const { request_id } = (await analyze(proposal)).body;
  const results = await Promise.allSettled([
    approve(request_id, { rank: 1 }),
    approve(request_id, { rank: 2 }),
  ]);
  const success = results.find(result => result.status === "fulfilled");
  const conflict = results.find(result => result.status === "rejected");
  assert.ok(success && conflict);
  assert.equal(success.value.statusCode, 201);
  assert.equal(conflict.reason.statusCode, 409);

  const saved = await db.query(
    `SELECT r.status, c.candidate_id FROM projects.requests r
     JOIN decisions.chosen c ON c.request_id = r.id WHERE r.id = $1`,
    [request_id],
  );
  assert.deepEqual(saved.rows, [{ status: "approved", candidate_id: success.value.body.data.candidate_id }]);
});
