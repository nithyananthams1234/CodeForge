# CodeForge Security Review

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟡 MEDIUM | backend/app/services/git_repository.py | 35-58 | Git HTTP redirects were previously not explicitly disabled. This is now mitigated by `http.followRedirects=false`; direct-host allowlisting remains. | 9/10 |
| 2 | 🟡 MEDIUM | backend/app/services/test_runner.py | 48-68 | Docker execution now uses a configurable `--storage-opt`; the default is `size=2g`, with platform support subject to Docker storage-driver support. | 9/10 |

## Existing Controls

- ZIP upload is limited by compressed size, entry count, total uncompressed size,
  individual file size, extraction depth, and compression ratio.
- ZIP traversal, Windows absolute/UNC paths, backslashes, null bytes, duplicate
  and case-conflicting paths, symlinks, special files, encrypted entries, and
  too-deep paths are rejected.
- Repository uploads are extracted into UUID workspaces under the backend uploads
  directory and cleaned on failure.
- Remote Git imports allow only HTTPS URLs on configured hosts and full commit hashes.
- Python, Node, Java, and Go Docker runners use disposable workspaces, network
  isolation, read-only mounts, dropped capabilities, no-new-privileges,
  non-root users, PID limits, CPU/memory limits, and bounded execution.
- Provider credentials are server-side and are not passed to test containers.
- Standalone and Harbor exports reject unsafe paths, symlinks, secret patterns,
  and traversal.

## Tests

- Full backend suite: 136 passed, 4 skipped, 59 subtests passed.
- ZIP upload security tests: included in the maintained suite.
- Mocked Playwright suite: 4 passed.
- Docker availability: Docker ready.
- Docker isolation behavior: implementation inspected; container runtime smoke
  evidence is not yet recorded for every security option.

## Known Limitations

- Docker Desktop support for every Linux security option can vary by platform.
- Git redirect/DNS behavior remains a deployment-level SSRF consideration.
- This is suitable for a controlled local prototype, not a production multi-user
  internet deployment without additional network and host controls.
