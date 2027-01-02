import assert from "node:assert/strict";
import test from "node:test";
import { runnerImport } from "vite";

const { module: { createInfiniteTokenAccess } } = await runnerImport("./src/lib/infinite-token-access.ts", { configFile: false });

test("star gate is removed: verification always unlocks", async () => {
  const statuses = [], checking = [];
  const controller = createInfiniteTokenAccess({
    invoke: async () => { throw new Error("must not call GitHub gate"); },
    onChange: status => statuses.push(status),
    onChecking: value => checking.push(value),
  });
  await controller.check();
  assert.deepEqual(statuses, ["starred"]);
  assert.deepEqual(checking, [true, false]);
});

test("unmounted pages ignore late verifications", async () => {
  const statuses = [];
  const controller = createInfiniteTokenAccess({ invoke: async () => "starred", onChange: s => statuses.push(s), onChecking: () => {} });
  controller.dispose();
  await controller.check();
  assert.deepEqual(statuses, []);
});
