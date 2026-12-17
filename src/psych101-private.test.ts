import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { chmodSync, copyFileSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { loadTask } from "./loader.js";
import { assertAgentDataBoundary, assertNoEvaluatorWorkspace } from "./workflow.js";
import { isPsych101Panel, prepareEvaluatorData, readEvaluatorLock, verifyEvaluatorData } from "./evaluator.js";
import { evaluatorTool } from "./private-score.js";

const psych = resolve("tasks/psychology");
const selection = join(psych, "six-domain-selection.csv");
const ids = readFileSync(selection, "utf8").trim().split(/\r?\n/).slice(1).map(row => row.split(",")[1]);

test("the private adapter covers exactly the six byte+EOS tasks, keeping both public splits", () => {
  assert.equal(new Set(ids).size, 6);
  for (const id of ids) {
    const task = loadTask(join(psych, id));
    assert.ok(isPsych101Panel(task));
    const lock = readEvaluatorLock(task);
    assert.equal(lock.schema, "bpb-evaluator-source/1");
    assert.deepEqual(lock.files.map(x => x.name), ["test.jsonl"]);
    assert.deepEqual(task.datasets.filter(d => d.scope === "public").map(d => d.name), ["train.jsonl", "valid.jsonl"]);
    assert.equal(evaluatorTool(task, "score.py"), join(psych, "_shared/evaluator/score.py"));
    assertAgentDataBoundary(task);
  }
  assert.equal(isPsych101Panel(loadTask(join(psych, "psych101-lefebvre2017behavioural-exp1"))), false);
});

function fixture() {
  const base = realpathSync(mkdtempSync(join(tmpdir(), "psych101-private-")));
  const task = loadTask(join(psych, ids[0]));
  const lock = readEvaluatorLock(task);
  const root = join(base, "checkout/tasks/psychology");
  task.dir = join(root, ids[0]);
  mkdirSync(task.dir, { recursive: true });
  copyFileSync(selection, join(root, "six-domain-selection.csv"));
  const bytes = Buffer.from("synthetic owner payload\n");
  const binding = { sha256: createHash("sha256").update(bytes).digest("hex"), bytes: bytes.length };
  Object.assign(lock.files[0], binding);
  Object.assign(task.datasets.find(d => d.scope === "private")!, binding);
  writeFileSync(join(task.dir, "evaluator.lock"), JSON.stringify(lock));
  const splits = join(base, "splits"), output = join(base, "owner/evaluator");
  mkdirSync(join(splits, ids[0]), { recursive: true, mode: 0o700 });
  const input = join(splits, ids[0], "test.jsonl");
  writeFileSync(input, bytes, { mode: 0o600 });
  return { base, task, splits, output, input, bytes, prepare: () => prepareEvaluatorData(task, output, { psych101Splits: splits }) };
}

test("local Test import is owner-only, hash bound and excluded from Agent workspaces", async () => {
  const f = fixture();
  try {
    assert.throws(() => assertNoEvaluatorWorkspace(f.splits), /evaluator data/);
    await assert.rejects(prepareEvaluatorData(f.task, join(f.task.dir, "../evaluator"), { psych101Splits: f.splits }), /outside the repository/);
    await assert.rejects(prepareEvaluatorData(f.task, f.output, { psych101Splits: f.splits, fetch: true }), /cannot be combined/);
    chmodSync(f.input, 0o644);
    await assert.rejects(f.prepare(), /owner-only/);
    chmodSync(f.input, 0o600);
    writeFileSync(f.input, Buffer.alloc(f.bytes.length));
    await assert.rejects(f.prepare(), /SHA-256/);
    writeFileSync(f.input, f.bytes);
    assert.deepEqual(await f.prepare(), await f.prepare());
    assert.throws(() => assertNoEvaluatorWorkspace(join(f.output, "child")), /evaluator data/);
    const workspace = join(f.base, "workspace");
    mkdirSync(workspace);
    symlinkSync(f.output, join(workspace, "link"));
    assert.throws(() => assertNoEvaluatorWorkspace(workspace), /evaluator data/);
    const file = join(f.output, "test.jsonl");
    assert.equal(lstatSync(file).mode & 0o777, 0o600);
    assert.notEqual(lstatSync(file).ino, lstatSync(f.input).ino);
    chmodSync(file, 0o644);
    await assert.rejects(verifyEvaluatorData(f.task, f.output), /owner-only/);
    chmodSync(file, 0o600);
    writeFileSync(file, "tampered");
    await assert.rejects(verifyEvaluatorData(f.task, f.output), /SHA-256/);
  } finally { rmSync(f.base, { recursive: true, force: true }); }
});

test("Agent and public CLI paths reject owner options or unisolated panel execution", () => {
  for (const [args, expected] of [
    [["prepare", ids[0], "--psych101-splits", "secret"], /owner Test options/],
    [["run", ids[0], "--adapter", "command", "--command", "true"], /Psych-101 panel command Agents/],
    [["score", "unused", "--isolation", "linux-seccomp"], /isolation/],
    [["score", "unused", "--private", "--evaluator-root", "unused", "--isolation", "process"], /requires --isolation docker/],
  ] as const) {
    const result = spawnSync(process.execPath, ["dist/cli.js", ...args], { encoding: "utf8" });
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, expected);
  }
});
