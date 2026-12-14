# Contributing

Reproducible issues, documentation improvements, and focused fixes are welcome. Start with the [README](README.md), [platform and SDK guide](docs/platform.md), and [security reporting policy](SECURITY.md). For substantial behavior or interface changes, open an issue describing the use case first.

## Development environment

```bash
python3 -m venv .venv
.venv/bin/python -m pip install '.[platform,models,dev]'
# Node.js is needed only for frontend development; Node 22 has been tested.
npm --prefix frontend ci
python3 -I frontend/collect-licenses.py
npm --prefix frontend run build
```

Frontend output goes into the Python package's `static/` directory; never edit generated JS/CSS manually. Keep the lockfile and recheck [third-party notices](THIRD_PARTY.md) when dependencies change. React components share the notice from `frontend/node_modules/react/LICENSE`; Lucide's complete notice comes from `frontend/node_modules/lucide-react/LICENSE`.

## Targeted tests

```bash
.venv/bin/python -m pytest tests/test_platform_core.py tests/test_platform_api.py \
  --basetemp="$(mktemp -d /tmp/mach-tests.XXXXXX)/cases"
```

Choose tests for the affected scope in batches of at most three files. Do not substitute the parallel upstream suite for diagnosis. The established Git engine requires independent Python 3.15; see [engine verification](docs/legacy.md#targeted-verification).

Browser tests use a production build and independent configuration:

```bash
# Terminal one: choose an unused loopback port.
.venv/bin/mach --home "$PWD/.work/e2e" serve --port 18787 --no-scheduler
# Terminal two: explicitly install Playwright Chromium if needed.
npm --prefix frontend exec -- playwright install chromium
MACH_TEST_HOME="$PWD/.work/e2e" MACH_TEST_URL=http://127.0.0.1:18787 \
  npm --prefix frontend run test:e2e -- e2e/onboarding.spec.ts
```

The first-run case requires an empty resource configuration. Tests verify the backend config path; never point them at a live console. Broader browser cases require dedicated fixture inputs. Missing fixtures are failures or unverified prerequisites, never successful acceptance.

## Change boundaries

- Use temporary directories and explicit `--home`. Never modify contributors' real policies, business directories, authentication, or systemd services.
- New resources start disabled. Preserve path/identity checks, sandboxing, freezes, budgets, and publication SHA gates.
- Tests must not invoke paid models or publish externally. Identify unverified scope when real-environment acceptance requires separate authorization.
- Report failure, partial execution, unknown outcomes, and cancellation truthfully. Cancellation is not undo.
- Keep owned documentation, skills, prompts, UI, diagnostics, comments, and ordinary fixtures in English. Preserve genuine Unicode payload tests and compatibility data such as installed-program ownership markers or localized protected-directory names.
- Preserve upstream copyright, LICENSE/NOTICE, and modification notices. Regenerate production assets and source patches instead of hand-editing generated records.
- Pull requests should describe user-visible changes, reproduction/check commands, actual results, and limits. Never commit `.env`, runtime state, logs, private paths, or model authentication.

By contributing, you confirm your right to provide the material and agree to license your own contributions under the project's MIT license. Third-party material retains its original terms. There is no additional CLA or manually signed release process.
