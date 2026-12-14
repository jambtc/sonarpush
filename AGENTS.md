# Sonarpush development rules

Before building a new component or subsystem, search GitHub for maintained
implementations that could be reused or extended. Check license compatibility,
recent maintenance, security history, dependency weight and fit with Sonarpush's
CPU-local architecture. Record the decision in the relevant SIP when it affects
architecture or adds a dependency.
SIPs are kept outside this public repository, in the maintainer's private documentation. Its local path is in `CLAUDE.local.md`, which is not versioned; if that file is missing, ask the maintainer.

Prefer a focused integration with an existing project over a parallel custom
implementation. Write new code when available projects are incompatible,
unmaintained, unsafe, excessively heavy or slower to integrate and maintain.

## Mandatory verification before commits

Before every commit, run the relevant tests and project checks on the final
changes, including existing tests for every affected module, not only newly
added tests. Inspect the final diff. Commit only after those checks pass;
if verification cannot run, report the blocker before committing.

Verify both CI jobs before committing: the complete Python and frontend test
suites, lint, type checks, Alembic upgrade/check on a disposable database,
frontend build, Compose validation and image build. Run tests as a non-root
user so permission errors cannot be hidden by Docker root. Test fixtures must
keep every writable archive/cache path under tmp_path. If any check fails or
cannot run, stop before committing and report it.
