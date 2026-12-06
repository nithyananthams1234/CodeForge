export function createAuthenticatedHeaders(headers = {}, accessToken = "") {
  const result = { ...headers };
  if (accessToken) {
    result.Authorization = `Bearer ${accessToken}`;
  }
  return result;
}

export function createValidationPayload(taskPackage, includeMutationEvidence) {
  return {
    task_package: taskPackage,
    include_mutation_evidence: includeMutationEvidence,
  };
}

export function createExportPayload(taskPackage, exportExcludedPaths) {
  return {
    task_package: taskPackage,
    export_excluded_paths: exportExcludedPaths,
  };
}
