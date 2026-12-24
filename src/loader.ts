/**
 * loader.ts — Load a Task instance from a `tasks/<id>/` directory.
 */
import { readFileSync, existsSync, lstatSync } from "node:fs";
import { join, basename } from "node:path";
import { parse as parseYaml } from "yaml";
import { type Task, type TaskMeta, type TaskTurn, type Rubric, type ScorerSpec, type TaskGate, DEFAULT_RUBRIC, DEFAULT_SCORERS, validateTask } from "./task.js";
import { parseDataManifest } from "./data/manifest.js";

function readYaml(path: string): any {
  return parseYaml(readFileSync(path, "utf8"));
}

function promptFile(dir: string, template: string): string {
  if (typeof template !== "string" || !/^[a-z0-9][a-z0-9-]{0,63}$/.test(template)) {
    throw new Error(`${dir}: expected a template name and nonempty turn text`);
  }
  const shared = join(dir, "..", "_shared");
  const folder = join(shared, "prompts");
  const path = join(folder, `${template}.md`);
  if (!lstatSync(shared).isDirectory() || !lstatSync(folder).isDirectory() || !lstatSync(path).isFile()) {
    throw new Error(`${dir}: prompt template must be a regular file under _shared/prompts`);
  }
  return readFileSync(path, "utf8").trim();
}

/** A shared protocol can be paired with a short, independently selected instruction. */
function renderTurn(dir: string, send: string, template?: string, instruction?: string): string {
  if (template === undefined && instruction === undefined) return send;
  if (template === undefined || typeof send !== "string" || !send.trim())
    throw new Error(`${dir}: expected a template name and nonempty turn text`);
  const parts = promptFile(dir, template).split("{{task}}");
  if (parts.length !== 2) throw new Error(`${dir}: expected exactly one {{task}} placeholder`);
  const body = parts.join(send.trim());
  if (instruction === undefined) return body;
  const intro = promptFile(dir, instruction);
  if (!intro || intro.includes("{{task}}")) throw new Error(`${dir}: invalid prompt instruction`);
  return `${intro}\n\n${body}`;
}

/** Load + validate a single task directory. */
export function loadTask(dir: string): Task {
  const id = basename(dir);
  const metaRaw = readYaml(join(dir, "task.yaml")) ?? {};
  const meta: TaskMeta = {
    id: metaRaw.id ?? id,
    domain: metaRaw.domain ?? "",
    summary: metaRaw.summary ?? "",
    expectedArtifacts: (metaRaw.expected_artifacts ?? metaRaw.expectedArtifacts ?? []).map((a: any) =>
      typeof a === "string" ? { workspace: a } : { workspace: a.workspace }),
    timeoutMin: metaRaw.timeout_min !== undefined ? metaRaw.timeout_min : (metaRaw.timeoutMin !== undefined ? metaRaw.timeoutMin : 60),
    budgetTokens: metaRaw.budget_tokens !== undefined ? metaRaw.budget_tokens : (metaRaw.budgetTokens !== undefined ? metaRaw.budgetTokens : 500000),
    evaluation: metaRaw.evaluation === undefined ? undefined : { primaryMetric: metaRaw.evaluation?.primary_metric, ...(metaRaw.evaluation?.profile === undefined ? {} : { profile: metaRaw.evaluation.profile }) },
    requires: metaRaw.requires ?? {},
    version: metaRaw.version != null ? String(metaRaw.version) : "unversioned",
    createdAt: metaRaw.created_at != null ? String(metaRaw.created_at) : undefined,
    visibility: metaRaw.visibility === "heldout" ? "heldout" : "public", // 规范化;非法值的报错交 validate(读 raw)
    category: typeof metaRaw.category === "string" ? metaRaw.category : undefined,
    gate: parseGate(metaRaw.gate),
  };

  const turnsRaw = readYaml(join(dir, "prompt", "turns.yaml")) ?? [];
  const turns: TaskTurn[] = (Array.isArray(turnsRaw) ? turnsRaw : turnsRaw.turns ?? []).map((t: any) =>
    typeof t === "string" ? { send: t } : { send: renderTurn(dir, t.send, t.template, t.instruction), then: t.then ?? "wait_idle" });

  const askUserPath = join(dir, "prompt", "ask_user.yaml");
  const askUser: Record<string, string> = existsSync(askUserPath) ? (readYaml(askUserPath) ?? {}) : {};

  const rubricPath = join(dir, "rubric.yaml");
  const rubric: Rubric = existsSync(rubricPath)
    ? { dimensions: readYaml(rubricPath)?.dimensions ?? DEFAULT_RUBRIC.dimensions }
    : DEFAULT_RUBRIC;

  const scorers = parseScorers(metaRaw.scoring);

  const dataLockPath = join(dir, "data.lock");
  const datasets = existsSync(dataLockPath)
    ? parseDataManifest(readYaml(dataLockPath)).datasets
    : [];

  const task: Task = { meta, turns, askUser, rubric, scorers, datasets, dir };
  validateTask(task);
  return task;
}

/** Resolve an ask_user answer for a question, by first matching pattern then `default`. */
export function answerFor(askUser: Record<string, string>, question: string): string | undefined {
  for (const [pattern, answer] of Object.entries(askUser)) {
    if (pattern === "default") continue;
    try { if (new RegExp(pattern, "i").test(question)) return answer; } catch { /* literal */ if (question.includes(pattern)) return answer; }
  }
  return askUser.default;
}

/** 从 task.yaml 的 `scoring` 段解析 scorer 列表；缺省回落 DEFAULT_SCORERS。
 *  保持 kind 原样(不强转)，让 validateTask 统一把关缺失/非法 kind。 */
export function parseScorers(scoringRaw: any): ScorerSpec[] {
  const list = scoringRaw?.scorers;
  if (!Array.isArray(list) || list.length === 0) return DEFAULT_SCORERS;
  return list.map((s: any, i: number) => {
    if (s == null || typeof s !== "object" || Array.isArray(s))
      throw new Error(`scoring.scorers[${i}] must be a mapping with a 'kind'`);
    return { ...s };
  });
}

/** 解析 task.yaml 的 gate 段(snake_case → camelCase);无则 undefined。 */
export function parseGate(raw: any): TaskGate | undefined {
  if (raw == null || typeof raw !== "object") return undefined;
  const g: TaskGate = {};
  if (typeof raw.oracle_min === "number") g.oracleMin = raw.oracle_min;
  if (typeof raw.nop_max === "number") g.nopMax = raw.nop_max;
  return Object.keys(g).length ? g : undefined;
}
