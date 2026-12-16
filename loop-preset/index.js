// Loop engineering team loader.
//
// Reads team.json and one Claude-style subagent file per role from agents/,
// then registers each as a DSH agent preset. The lead preset's subagent tool is
// wired to the role presets, so the lead can start a teammate with
// `agent_preset` instead of pasting the role's instructions into the prompt.
//
// A Claude-style file is markdown with YAML frontmatter:
//
//   ---
//   name: loop-db
//   title: Loop database developer
//   description: Owns schema, migrations, queries and data integrity.
//   tools: Read, Write, Edit, Grep, Glob, Bash, TodoWrite, Job
//   order: 12
//   model: inherit
//   ---
//   You are the database developer ...
//
// `name` is the preset id, `tools` uses Claude Code tool names and is mapped to
// DSH tool plugins, and the body becomes the persona prompt. `title`, `order`
// and `model` are optional; `model` is accepted for Claude compatibility and
// the child LLM follows DSH's own routing.
//
// The frontmatter reader is a flat `key: value` subset of YAML, with comma
// lists or block lists for `tools`. Block scalars and nested mappings are not
// parsed; keep those out of agent files.

import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));

/** Claude-style tool names this importer understands. */
export const KNOWN_TOOLS = new Set([
  "Read",
  "Write",
  "Edit",
  "MultiEdit",
  "Glob",
  "Grep",
  "LS",
  "Bash",
  "TodoWrite",
  "Job",
  "AskUserQuestion",
  "Skill",
  "Agent",
  "Task",
  "Present",
  "WebFetch",
  "WebSearch",
]);

const NAME_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

function unquote(value) {
  if (value.length >= 2) {
    const first = value[0];
    const last = value[value.length - 1];
    if ((first === '"' && last === '"') || (first === "'" && last === "'")) {
      return value.slice(1, -1);
    }
  }
  return value;
}

/** Parse one Claude-style agent file into metadata plus persona body. */
export function parseAgentFile(text, file = "agent") {
  if (!text.startsWith("---")) {
    throw new Error(`${file}: missing YAML frontmatter`);
  }
  const end = text.indexOf("\n---", 3);
  if (end === -1) {
    throw new Error(`${file}: unterminated YAML frontmatter`);
  }
  const header = text.slice(4, end);
  const body = text.slice(end + 4).trim();
  const meta = {};
  const lines = header.split("\n");
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index].trimEnd();
    if (!line.trim() || line.trim().startsWith("#")) continue;
    const split = line.indexOf(":");
    if (split === -1) {
      throw new Error(`${file}: malformed frontmatter line: ${line.trim()}`);
    }
    const key = line.slice(0, split).trim();
    let value = line.slice(split + 1).trim();
    if (value === "" && key === "tools") {
      // YAML block list: tools: followed by "  - Read" lines.
      const items = [];
      while (index + 1 < lines.length && /^\s*-\s+/.test(lines[index + 1])) {
        index += 1;
        items.push(unquote(lines[index].replace(/^\s*-\s+/, "").trim()));
      }
      meta[key] = items.join(",");
      continue;
    }
    if (/^[>|][+-]?$/.test(value)) {
      throw new Error(`${file}: block scalars are not supported (${key})`);
    }
    if (value === "" && index + 1 < lines.length && /^\s+\S/.test(lines[index + 1])) {
      throw new Error(`${file}: nested mappings are not supported (${key})`);
    }
    if (value.startsWith("[") && value.endsWith("]")) {
      value = value.slice(1, -1);
    }
    meta[key] = unquote(value);
  }

  const tools = (meta.tools || "")
    .split(",")
    .map((tool) => unquote(tool.trim()))
    .filter(Boolean);
  const order = meta.order === undefined ? 999 : Number(meta.order);
  const agent = {
    name: meta.name || "",
    title: meta.title || meta.name || "",
    description: meta.description || "",
    tools,
    order,
    model: meta.model || "inherit",
    body,
    file,
  };

  if (!NAME_RE.test(agent.name)) {
    throw new Error(`${file}: name must be lowercase letters, digits and hyphens`);
  }
  if (!agent.description) {
    throw new Error(`${file}: description is required`);
  }
  if (!agent.body) {
    throw new Error(`${file}: persona body is empty`);
  }
  if (!Number.isFinite(agent.order)) {
    throw new Error(`${file}: order must be a number`);
  }
  for (const tool of agent.tools) {
    if (!KNOWN_TOOLS.has(tool)) {
      throw new Error(`${file}: unknown tool ${JSON.stringify(tool)}`);
    }
  }
  return agent;
}

/** Load team.json and every agent file, validating the roster. */
export function loadTeam(dir = HERE) {
  let team;
  try {
    team = JSON.parse(readFileSync(join(dir, "team.json"), "utf8"));
  } catch (error) {
    throw new Error(`team.json: ${error.message}`);
  }
  if (!team.lead) {
    throw new Error("team.json: lead is required");
  }
  if (!team.defaultChild) {
    throw new Error("team.json: defaultChild is required");
  }
  const agentsDir = join(dir, team.agentsDir || "agents");
  const files = readdirSync(agentsDir)
    .filter((file) => file.endsWith(".md"))
    .sort();
  if (files.length === 0) {
    throw new Error(`${agentsDir}: no agent files`);
  }
  const agents = files.map((file) =>
    parseAgentFile(readFileSync(join(agentsDir, file), "utf8"), file),
  );

  const names = new Set();
  const orders = new Set();
  for (const agent of agents) {
    if (names.has(agent.name)) {
      throw new Error(`duplicate agent name: ${agent.name}`);
    }
    names.add(agent.name);
    if (orders.has(agent.order)) {
      throw new Error(`duplicate preset order: ${agent.order}`);
    }
    orders.add(agent.order);
  }
  if (!names.has(team.lead)) {
    throw new Error(`team.json: lead ${team.lead} has no agent file`);
  }
  if (!names.has(team.defaultChild)) {
    throw new Error(`team.json: defaultChild ${team.defaultChild} has no agent file`);
  }
  if (team.defaultChild === team.lead) {
    throw new Error("team.json: defaultChild must be a teammate, not the lead");
  }
  agents.sort((left, right) => left.order - right.order || left.name.localeCompare(right.name));
  return { team, agents };
}

/** Map Claude-style tool names to DSH plugin rows for one agent. */
export function buildPlugins(agent, team, members) {
  const has = (name) => agent.tools.includes(name);
  const plugins = [
    { id: "persona", name: "@deepseek-ai/dsh-persona", config: { prefix: agent.body } },
    {
      id: "agent-instructions",
      name: "@deepseek-ai/dsh-agent-instructions",
      config: { maxBytes: 65536 },
    },
    { id: "time-context", name: "@deepseek-ai/dsh-time-context" },
  ];

  if (has("Bash")) {
    const windows = process.platform === "win32";
    plugins.push(
      windows
        ? { id: "tool-pwsh", name: "@deepseek-ai/dsh-tool-pwsh" }
        : { id: "tool-bash", name: "@deepseek-ai/dsh-tool-bash" },
    );
  }
  if (has("Read") || has("Write") || has("Edit") || has("MultiEdit")) {
    // dsh-tool-fs can register each tool separately, so a read-only role keeps
    // its read tool without inheriting write or edit.
    plugins.push({
      id: "tool-fs",
      name: "@deepseek-ai/dsh-tool-fs",
      config: {
        read: has("Read"),
        write: has("Write"),
        edit: has("Edit"),
        readImage: has("Read"),
        applyPatch: has("MultiEdit"),
      },
    });
  }
  if (has("Glob") || has("Grep") || has("LS")) {
    plugins.push({
      id: "tool-fs-search",
      name: "@deepseek-ai/dsh-tool-fs-search",
      // Required by the plugin; it has no fallback of its own.
      config: { sampleOverCapGlobResults: false },
    });
  }
  if (has("Job")) {
    plugins.push({ id: "tool-jobs", name: "@deepseek-ai/dsh-tool-jobs" });
  }
  if (has("TodoWrite")) {
    plugins.push({
      id: "tool-todo",
      name: "@deepseek-ai/dsh-tool-todo",
      config: { allowParallelInProgress: true },
    });
  }
  if (has("AskUserQuestion")) {
    plugins.push({ id: "tool-ask-user", name: "@deepseek-ai/dsh-tool-ask-user" });
  }
  if (has("Skill")) {
    plugins.push({ id: "skill-filesystem", name: "@deepseek-ai/dsh-skill-filesystem" });
    plugins.push({ id: "tool-skill", name: "@deepseek-ai/dsh-tool-skill" });
  }
  if (has("Agent") || has("Task")) {
    const lead = agent.name === team.lead;
    plugins.push({
      id: "tool-subagent-control",
      name: "@deepseek-ai/dsh-tool-subagent-control",
      config: { interrupt: true },
    });
    const spawn = {
      provider: "spawn",
      toolName: "subagent",
      modelSelection: false,
      modelDiscovery: false,
    };
    if (lead) {
      spawn.agentPreset = team.defaultChild;
      spawn.allowedAgentPresets = members;
    }
    plugins.push({ id: "tool-subagent", name: "@deepseek-ai/dsh-tool-subagent", config: spawn });
    plugins.push({
      id: "tool-subagent-fork",
      name: "@deepseek-ai/dsh-tool-subagent",
      config: { provider: "fork", toolName: "subagent_fork" },
    });
  }
  if (has("Present")) {
    plugins.push({ id: "present", name: "@deepseek-ai/dsh-tool-present" });
  }
  if (has("WebFetch") || has("WebSearch")) {
    plugins.push({ id: "tool-web", name: "@deepseek-ai/dsh-tool-web" });
  }
  if (agent.name === team.lead) {
    plugins.push({
      id: "compaction",
      name: "cordis:group",
      group: true,
      isolate: { compaction: true, toolResultPruner: true },
      config: [
        { id: "compaction-basic", name: "@deepseek-ai/dsh-compaction-basic" },
        { id: "command-compact", name: "@deepseek-ai/dsh-command-compact" },
        {
          id: "tool-result-pruner",
          name: "@deepseek-ai/dsh-compaction-tool-result-pruner",
          config: { thresholdChars: 8192, headChars: 4096, tailChars: 1024 },
        },
      ],
    });
  }
  return plugins;
}

/** Build the DSH preset definition for one imported agent. */
export function buildDefinition(agent, team, members) {
  return {
    id: agent.name,
    name: agent.title,
    description: agent.description,
    order: agent.order,
    plugins: buildPlugins(agent, team, members),
  };
}

/** Load and build every preset definition for the team. */
export function buildDefinitions(dir = HERE) {
  const { team, agents } = loadTeam(dir);
  const members = agents.filter((agent) => agent.name !== team.lead).map((agent) => agent.name);
  return agents.map((agent) => buildDefinition(agent, team, members));
}

export const inject = ["agentPresets"];

/** Throw when any registered preset is missing or broken in the roster. */
export async function assertMounted(ctx, ids) {
  const roster = await ctx.agentPresets.list();
  const byId = new Map(roster.map((row) => [row.id, row]));
  const problems = [];
  for (const id of ids) {
    const row = byId.get(id);
    if (row === undefined) {
      problems.push(`${id}: missing after registration`);
    } else if (row.broken !== undefined) {
      problems.push(`${id}: ${row.broken}`);
    }
  }
  if (problems.length > 0) {
    throw new Error(`loop team presets failed to activate: ${problems.join("; ")}`);
  }
}

/** Register the imported agents as presets for the lifetime of this plugin. */
export async function apply(ctx, config = {}) {
  const dir = config.dir || HERE;
  const definitions = buildDefinitions(dir);
  const disposers = [];
  const disposeAll = async () => {
    // A failing disposer must not replace the activation error being reported.
    await Promise.allSettled(disposers.map((dispose) => dispose()));
  };
  try {
    for (const definition of definitions) {
      disposers.push(await ctx.agentPresets.register(definition));
    }
    // The registry keeps a definition whose plugins failed to activate and only
    // reports it as broken; check the roster so half a team cannot look loaded.
    await assertMounted(
      ctx,
      definitions.map((definition) => definition.id),
    );
  } catch (error) {
    await disposeAll();
    throw error;
  }
  ctx.effect(
    () => async () => {
      await disposeAll();
    },
    "loop-team",
  );
}
