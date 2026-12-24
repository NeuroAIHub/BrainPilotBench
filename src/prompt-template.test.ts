import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { parse } from "yaml";
import { loadTask } from "./loader.js";
import { taskPromptMarkdown } from "./workflow.js";

test("six pairs have distinct instructions and identical experiments, scoring and budgets", () => {
  const root = resolve("tasks/psychology");
  const ids = readFileSync(join(root, "six-domain-selection.csv"), "utf8")
    .trim().split(/\r?\n/).slice(1).map(row => row.split(",")[1]);
  const template = readFileSync(join(root, "_shared/prompts/cognitive-modeling-v1.md"), "utf8").trim();
  const contracts = ids.map(id => JSON.parse(readFileSync(join(root, id, "contract.json"), "utf8")));
  const descriptions = new Set<string>();
  for (const contract of contracts) {
    const dir = join(root, contract.task_id);
    const raw = parse(readFileSync(join(dir, "prompt/turns.yaml"), "utf8"));
    assert.equal(raw.length, 1);
    const description = raw[0].send;
    descriptions.add(description);
    assert.equal(raw[0].template, "cognitive-modeling-v1");
    assert.ok(description.includes(contract.experiment_id));
    assert.ok(!description.includes("behavior_baselines/"));
    const task = loadTask(dir);
    const send = template.replace("{{task}}", () => description);
    const open = loadTask(dir + "-open");
    const instruction = (name: string) => readFileSync(join(root, "_shared/prompts", name + ".md"), "utf8").trim();
    for (const [variant, name] of [[task, "cognitive"], [open, "open"]] as const) {
      assert.deepEqual(variant.turns, [{ send: instruction(name) + "\n\n" + send, then: "wait_idle" }]);
      const workspace = taskPromptMarkdown(variant);
      assert.ok(workspace.includes(variant.turns[0].send));
      assert.doesNotMatch(workspace, /\{\{task\}\}/);
      for (const { cognitive_baseline } of contracts) assert.ok(!workspace.includes(cognitive_baseline.id));
    }
    assert.match(task.turns[0].send, /non-neural computational cognitive model/);
    assert.match(open.turns[0].send, /free to choose any modeling approach/);
    assert.doesNotMatch(taskPromptMarkdown(open), /non-neural|Fit a cognitive mechanism|psychological meaning/);
    assert.deepEqual({ ...open.meta, id: task.meta.id, createdAt: task.meta.createdAt }, task.meta);
    assert.deepEqual(open.scorers, task.scorers);
    const openSpec = JSON.parse(readFileSync(join(open.dir, "contract.json"), "utf8"));
    assert.equal(openSpec.task_id, open.meta.id);
    assert.deepEqual({ ...openSpec, task_id: task.meta.id }, contract);
    assert.equal(contract.max_parameters, 100000);
    assert.deepEqual(contract.model_seeds, [0, 1, 2]);
    for (const requirement of ["fit-data", "holdout-data", "run.py valid", "predict_next", "257", "EOS",
      "mean_response_nll", "report.md", "seed-0", "seed-1", "seed-2"]) {
      assert.ok(send.includes(requirement), requirement);
    }
  }
  assert.equal(descriptions.size, 6);
});

test("turn templates use literal substitution and reject paths, linked files and ambiguous slots", () => {
  const base = mkdtempSync(join(tmpdir(), "bpb-prompt-"));
  try {
    const dir = join(base, "task");
    const folder = join(base, "_shared/prompts");
    mkdirSync(join(dir, "prompt"), { recursive: true });
    mkdirSync(folder, { recursive: true });
    writeFileSync(join(dir, "task.yaml"), "id: task\ndomain: test\nsummary: Test prompt\nexpected_artifacts: [report.md]\n");
    const template = join(folder, "test.md");
    function load(templateName?: string, send = "literal $&", instruction?: string) {
      writeFileSync(join(dir, "prompt/turns.yaml"), JSON.stringify([{ template: templateName, send, instruction }]));
      return loadTask(dir).turns[0].send;
    }
    assert.equal(load(), "literal $&");
    writeFileSync(template, "before {{task}} after\n");
    assert.equal(load("test"), "before literal $& after");
    assert.throws(() => load("../test"), /template name/);
    assert.throws(() => load("test", "text", "../test"), /template name/);
    assert.throws(() => load("test", "text", "test"), /invalid prompt instruction/);
    assert.throws(() => load("test", "   "), /nonempty/);
    symlinkSync(template, join(folder, "link.md"));
    assert.throws(() => load("link"), /regular file/);
    for (const invalid of ["no slot", "{{task}} twice {{task}}"]) {
      writeFileSync(template, invalid);
      assert.throws(() => load("test"), /exactly one/);
    }
  } finally { rmSync(base, { recursive: true, force: true }); }
});
