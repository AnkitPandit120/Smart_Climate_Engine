import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { it, type TestContext } from "node:test";

import { uploadFile } from "../src/controllers/files.controller.js";
import { pool } from "../src/db/pool.js";

async function analyzeUpload(t: TestContext, contents: Buffer) {
  const dir = mkdtempSync(join(tmpdir(), "csv-sample-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, "sample.csv");
  writeFileSync(path, contents);

  let payload: any;
  t.mock.method(globalThis, "fetch", async (_url: string, init: RequestInit) => {
    payload = JSON.parse(init.body as string);
    return Response.json({ summary: "sampled" });
  });
  t.mock.method(pool, "query", async () => ({ rows: [{}] }));
  const file = { originalname: "sample.csv", filename: "sample.csv", mimetype: "text/csv", size: contents.length, path };
  await uploadFile({ file, body: {} } as any, { status() { return this; }, json() {} } as any);
  assert.equal(payload.size_bytes, contents.length);
  return payload;
}

it("reports a clipped CSV without replacing the partial UTF-8 character", async (t) => {
  const prefix = "site,value\nA,1\n".padEnd(16383, "B");
  const sample = await analyzeUpload(t, Buffer.from(prefix + "雪,2\n"));
  assert.equal(sample.content_snippet, prefix);
  assert.equal(sample.sample_truncated, true);
  assert.equal(sample.sample_error, undefined);
});

it("keeps an exact 16 KiB file complete, including the UTF-8 BOM", async (t) => {
  const text = "\uFEFFsite,value\n" + "a".repeat(16368) + ",3";
  assert.equal(Buffer.byteLength(text), 16384);
  const sample = await analyzeUpload(t, Buffer.from(text));
  assert.equal(sample.content_snippet, text);
  assert.equal(sample.sample_truncated, false);
});

it("reports invalid UTF-8 within a complete CSV", async (t) => {
  const sample = await analyzeUpload(t, Buffer.concat([Buffer.from("site,value\n"), Buffer.from([0xff])]));
  assert.equal(sample.sample_error, "invalid_utf8");
  assert.equal(sample.content_snippet, "");
});
