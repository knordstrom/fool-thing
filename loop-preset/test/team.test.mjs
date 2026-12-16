import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { apply, buildDefinitions, loadTeam, parseAgentFile } from "../index.js";

const ORDER = [
  "loop",
  "loop-planner",
  "loop-db",
  "loop-backend",
  "loop-frontend",
  "loop-committer",
  "loop-reviewer",
];

test("the team files parse into the seven loop agents", () => {
  const { team, agents } = loadTeam();
  assert.equal(team.lead, "loop");
  assert.equal(team.defaultChild, "loop-planner");
  assert.deepEqual(agents.map((agent) => agent.name), ORDER);
  for (const agent of agents) {
    assert.ok(agent.description.length > 10, agent.name);
    assert.ok(agent.body.length > 200, agent.name);
    assert.ok(agent.tools.length > 0, agent.name);
  }
});

test("the lead can start every role by agent preset", () => {
  const definitions = buildDefinitions();
  const lead = definitions.find((definition) => definition.id === "loop");
  const spawn = lead.plugins.find((plugin) => plugin.id === "tool-subagent");
  assert.equal(spawn.config.agentPreset, "loop-planner");
  assert.deepEqual(spawn.config.allowedAgentPresets, ORDER.slice(1));
  for (const definition of definitions.filter((item) => item.id !== "loop")) {
    assert.equal(definition.plugins.some((plugin) => plugin.id === "tool-subagent"), false);
  }
});

test("tool lists map to DSH families and read-only roles stay read-only", () => {
  const byId = Object.fromEntries(buildDefinitions().map((definition) => [definition.id, definition]));
  const fsConfig = (id) => byId[id].plugins.find((plugin) => plugin.id === "tool-fs").config;
  assert.deepEqual(fsConfig("loop-planner"), {
    read: true,
    write: false,
    edit: false,
    readImage: false,
    applyPatch: false,
  });
  assert.equal(fsConfig("loop-db").write, true);
  assert.equal(fsConfig("loop-reviewer").write, false);
  assert.equal(fsConfig("loop-committer").edit, false);
  assert.ok(byId["loop"].plugins.some((plugin) => plugin.id === "tool-ask-user"));
  assert.ok(byId["loop"].plugins.some((plugin) => plugin.id === "compaction"));
  assert.ok(byId["loop-db"].plugins.some((plugin) => plugin.id === "tool-todo"));
  const shell = process.platform === "win32" ? "tool-pwsh" : "tool-bash";
  assert.ok(byId["loop"].plugins.some((plugin) => plugin.id === shell));
});

test("frontmatter problems are reported with the file name", () => {
  assert.throws(() => parseAgentFile("plain text", "x.md"), /x\.md: missing YAML frontmatter/);
  assert.throws(
    () => parseAgentFile("---\nname: x\ndescription: d\ntools: Telepathy\n---\nbody", "x.md"),
    /x\.md: unknown tool "Telepathy"/,
  );
  assert.throws(
    () => parseAgentFile("---\nname: Bad_Name\ndescription: d\n---\nbody", "x.md"),
    /name must be lowercase letters/,
  );
});

test("a broken roster fails instead of importing half a team", () => {
  const root = mkdtempSync(join(tmpdir(), "loop-team-"));
  const agents = join(root, "agents");
  mkdirSync(agents);
  const write = (file, body) => writeFileSync(join(agents, file), body);
  write("one.md", "---\nname: one\ndescription: first\ntools: Read\norder: 1\n---\nfirst body\n");
  write("two.md", "---\nname: two\ndescription: second\ntools: Read\norder: 1\n---\nsecond body\n");
  writeFileSync(
    join(root, "team.json"),
    JSON.stringify({ lead: "one", defaultChild: "two", agentsDir: "agents" }),
  );
  assert.throws(() => loadTeam(root), /duplicate preset order: 1/);

  write("two.md", "---\nname: two\ndescription: second\ntools: Read\norder: 2\n---\nsecond body\n");
  writeFileSync(
    join(root, "team.json"),
    JSON.stringify({ lead: "one", defaultChild: "one", agentsDir: "agents" }),
  );
  assert.throws(() => loadTeam(root), /defaultChild must be a teammate/);
});

test("apply registers every preset and disposes them together", async () => {
  const registered = [];
  let disposed = 0;
  let cleanup;
  const ctx = {
    agentPresets: {
      register: async (definition) => {
        registered.push(definition);
        return async () => {
          disposed += 1;
        };
      },
    },
    effect: (callback) => {
      cleanup = callback();
    },
  };
  await apply(ctx, {});
  assert.deepEqual(registered.map((definition) => definition.id), ORDER);
  assert.equal(typeof cleanup, "function");
  cleanup();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(disposed, ORDER.length);
});
