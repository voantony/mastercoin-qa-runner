# mastercoin-qa-runner

Public GitHub Actions helper for delegated QA test execution on `mastercoin-MSC/mastercoin-core` pull requests (per `CONTRIBUTING.md`: QA execution may be delegated to anyone; verdicts may not).

- No secrets or private data.
- Checks out an exact pinned commit SHA and verifies `git rev-parse HEAD`.
- Runs targeted test suites (including loopback/socket and optional `#[ignore]` tests) on `ubuntu-latest`.
- Produces a deterministic manifest (`manifest.json`), full log (`suite.log`), and `SHA256SUMS`.
