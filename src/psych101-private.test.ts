import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { chmodSync, copyFileSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { loadTask } from "./loader.js";
import { assertAgentDataBoundary, assertNoEvaluatorWorkspace } from "./workflow.js";
import { isPsych101Panel, psych101SourceId, prepareEvaluatorData, readEvaluatorLock, verifyEvaluatorData } from "./evaluator.js";
import { evaluatorTool } from "./private-score.js";

const psych = resolve("tasks/psychology");
const selection = join(psych, "six-domain-selection.csv");
const ids = readFileSync(selection, "utf8").trim().split(/\r?\n/).slice(1).map(row => row.split(",")[1]);

const paired = ids.flatMap(id => [id, id + "-open"]);
test("the private adapter binds twelve task IDs to six sets of splits", () => {
  assert.equal(new Set(paired).size, 12);
  for (const id of paired) {
    const task = loadTask(join(psych, id));
    assert.ok(isPsych101Panel(task));
    const lock = readEvaluatorLock(task);
    const source = id.replace(/-open$/, "");
    assert.equal(psych101SourceId(task), source);
    assert.equal(lock.task_id, id);
    const original = loadTask(join(psych, source));
    assert.deepEqual(lock.files, readEvaluatorLock(original).files);
    assert.deepEqual(task.datasets.filter(d => d.scope === "public"), original.datasets.filter(d => d.scope === "public"));
    assert.equal(lock.schema, "bpb-evaluator-source/1");
    assert.deepEqual(lock.files.map(x => x.name), ["test.jsonl"]);
    assert.deepEqual(task.datasets.filter(d => d.scope === "public").map(d => d.name), ["train.jsonl", "valid.jsonl"]);
    assert.equal(evaluatorTool(task, "score.py"), join(psych, "_shared/evaluator/score.py"));
    assertAgentDataBoundary(task);
  }
  assert.equal(isPsych101Panel(loadTask(join(psych, "psych101-lefebvre2017behavioural-exp1"))), false);
  const other = loadTask(join(psych, ids[0]));
  other.meta.id += "-open-open";
  assert.equal(isPsych101Panel(other), false);
});

function fixture(id = ids[0]) {
  const base = realpathSync(mkdtempSync(join(tmpdir(), "psych101-private-")));
  const task = loadTask(join(psych, id));
  const lock = readEvaluatorLock(task);
  const root = join(base, "checkout/tasks/psychology");
  task.dir = join(root, id);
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

for (const id of paired.slice(0, 2)) test(`owner-only Test import uses canonical splits and a task-bound receipt for ${id}`, async () => {
  const f = fixture(id);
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
    assert.equal(JSON.parse(readFileSync(join(f.output, ".bpb-evaluator.json"), "utf8")).task_id, id);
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
    [["run", ids[0] + "-open", "--adapter", "command", "--command", "true"], /Psych-101 panel command Agents/],
    [["score", "unused", "--isolation", "linux-seccomp"], /isolation/],
    [["score", "unused", "--private", "--evaluator-root", "unused", "--isolation", "process"], /requires --isolation docker/],
  ] as const) {
    const result = spawnSync(process.execPath, ["dist/cli.js", ...args], { encoding: "utf8" });
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, expected);
  }
});
