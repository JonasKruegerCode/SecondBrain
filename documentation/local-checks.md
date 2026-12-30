# Local checks

GitHub runs only the quick link and PWA unit tests on pull requests. Pushes to develop and main retain the two GHCR releases. Run the broader checks in a disposable local checkout with Python 3.12, Poetry 2.1.3, Node 24, Git, Docker Compose and OpenSSH. Use only synthetic fixtures.

```sh
set -eu
(cd backend && poetry sync --no-interaction && poetry run ruff check src/ tests/ && poetry run mypy src/ tests/ && poetry run pytest)
(cd frontend && npm ci && npm run typecheck && npm run test:proxy && npm run test:dev-security && npm run test:pwa && node --test tests/image-update-protocol.test.mjs && npm run build)
(cd frontend && npx playwright install chromium webkit)
(cd backend && SECOND_BRAIN_RUN_INDEX_INTEGRATION=1 poetry run pytest tests/integration/test_managed_indexes.py -v)
(cd backend && SECOND_BRAIN_SSH_ACCEPTANCE=1 poetry run pytest tests/integration/test_managed_ssh_git.py -v)
export PYTHONPATH=backend/src
python3 scripts/run-wiki-acceptance.py
python3 scripts/run-wiki-acceptance.py --first-start
python3 scripts/run-wiki-import-acceptance.py
python3 scripts/run-wiki-acceptance.py --scale
python3 scripts/run-wiki-acceptance.py --browser-engine webkit
python3 scripts/run-wiki-acceptance.py --browser-engine webkit --webkit-workers
SECOND_BRAIN_STACK_BROWSER=1 python3 scripts/run-wiki-stack-acceptance.py
```

For the retained-image test use a separate baseline directory. Keep the reports locally and check the number of cases actually executed.

```sh
mkdir -p .demo/update-baseline
git archive dceee9fd63ccd36b5c6d5bd0ebd6cb11b5e25477 | tar -x -C .demo/update-baseline
python3 scripts/run-wiki-update-acceptance.py --baseline-source .demo/update-baseline --pwa
```
