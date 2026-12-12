import assert from "node:assert/strict";
import test from "node:test";
import { promoteRefresh, requireApprovedDeploy } from "../scripts/production-operations.mjs";

const revision = "a".repeat(40);
const previous = "b".repeat(24);
const candidate = "c".repeat(24);
const unrelated = "d".repeat(24);

test("daily refresh accepts only the approved deployment or an exact same-revision refresh", () => {
  requireApprovedDeploy({ id: previous }, previous, revision);
  requireApprovedDeploy({ id: candidate, title: `Sovereign Agents roll refresh ${revision}` }, previous, revision);
  assert.throws(() => requireApprovedDeploy({ id: unrelated, title: "Another release" }, previous, revision),
    /outside the approved refresh lineage/);
  assert.throws(() => requireApprovedDeploy({ id: previous }, previous, "main"), /Invalid approved revision/);
});

test("a successful refresh keeps the verified candidate active", async () => {
  let active = previous;
  await promoteRefresh({
    previous, candidate, current: async () => active, publish: async (id) => { active = id; },
    smoke: async () => assert.equal(active, candidate),
  });
  assert.equal(active, candidate);
});

test("failed signed gateway validation restores and reports the prior deployment", async () => {
  let active = previous;
  const publications = [];
  await assert.rejects(promoteRefresh({
    previous, candidate, current: async () => active,
    publish: async (id) => { publications.push(id); active = id; },
    smoke: async () => { throw new Error("Signing challenge returned 503"); },
  }), /Previous production deployment restored/);
  assert.deepEqual(publications, [candidate, previous]);
  assert.equal(active, previous);
});

test("an ambiguous publish response still restores a candidate that became active", async () => {
  let active = previous;
  await assert.rejects(promoteRefresh({
    previous, candidate, current: async () => active,
    publish: async (id) => {
      active = id;
      if (id === candidate) throw new Error("Publication timed out");
    },
    smoke: async () => assert.fail("Publication was not confirmed"),
  }), /Previous production deployment restored/);
  assert.equal(active, previous);
});

test("a concurrent new release is never overwritten", async () => {
  const publications = [];
  let active = previous;
  await assert.rejects(promoteRefresh({
    previous, candidate, current: async () => active,
    publish: async (id) => { publications.push(id); active = id; },
    smoke: async () => { active = unrelated; throw new Error("A newer release became active"); },
  }), /Candidate is not active/);
  assert.deepEqual(publications, [candidate]);
  assert.equal(active, unrelated);
  await assert.rejects(promoteRefresh({
    previous, candidate, current: async () => active, publish: async () => assert.fail("Publication attempted"),
    smoke: async () => assert.fail("Production verification attempted"),
  }), /Production changed/);
});

test("a failed rollback is surfaced so operators know to intervene", async () => {
  let active = previous;
  await assert.rejects(promoteRefresh({
    previous, candidate, current: async () => active,
    publish: async (id) => {
      if (id === previous) throw new Error("Netlify refused the restore");
      active = id;
    },
    smoke: async () => { throw new Error("Signing challenge failed"); },
  }), /rollback could not be confirmed/);
  assert.equal(active, candidate);
});
