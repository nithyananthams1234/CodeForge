import assert from "node:assert/strict";
import test from "node:test";

import {
  createAuthenticatedHeaders,
  createExportPayload,
  createValidationPayload,
} from "../src/taskPayloads.js";

test("authenticated headers attach a bearer token without dropping existing headers", () => {
  assert.deepEqual(
    createAuthenticatedHeaders(
      { "Content-Type": "application/json" },
      "signed-token",
    ),
    {
      "Content-Type": "application/json",
      Authorization: "Bearer signed-token",
    },
  );
});

test("local-development requests keep their existing headers without a token", () => {
  assert.deepEqual(
    createAuthenticatedHeaders({ Accept: "application/json" }),
    { Accept: "application/json" },
  );
});

test("validation payload sends the mutation option to the validation endpoint", () => {
  const taskPackage = { task_id: "task-1" };

  assert.deepEqual(createValidationPayload(taskPackage, true), {
    task_package: taskPackage,
    include_mutation_evidence: true,
  });
});

test("export payload sends only export exclusions to the export endpoint", () => {
  const taskPackage = { task_id: "task-1" };

  assert.deepEqual(createExportPayload(taskPackage, ["docs/private.md"]), {
    task_package: taskPackage,
    export_excluded_paths: ["docs/private.md"],
  });
});
