# Project Guidelines

`yura-chess` is the backend for the Yandex Alice skill **«Шахматы с Юрой»**.
Before implementation, read the active product and dev plans under `docs/plans/`.

## Product invariants

- Every required game action must work on a voice-only Alice device.
- Never apply an ambiguous or low-confidence move; ask for clarification.
- Explain an illegal move specifically whenever the intended move can be reconstructed.
- Full UCI move history is canonical; FEN is only a derived snapshot.
- Repeated Alice requests must be idempotent and never produce a second move.
- Screen cards enhance the response but may not contain required information unavailable in speech.
- Stockfish never decides whether the player's move is legal.

## Architecture

- Runtime code lives under `src/yura_chess/`.
- Alice protocol adapters, application services, chess domain, storage, engine, voice, and presentation stay separate.
- Keep a modular monolith and a bounded pool of persistent Stockfish processes (two by default), each with its own lock.
- A search runs off the event loop under a hard deadline of at most 3 s that covers acquiring a worker and searching
  together; a busy pool waits at most `engine_acquire_timeout_seconds` inside that budget and then returns a controlled
  answer, and past one waiter per worker it fails immediately instead of queueing.
- Keep full game state server-side; Alice state contains only identifiers, revision, and replay metadata.
- Render board images in memory. Any byte cache must be bounded and disposable.
- Do not copy code or vocabulary verbatim from `axtrace/alisa_chess` until licensing is explicit.

## Delivery

- Implement one `### Task N` from the active Ralphex dev plan at a time.
- Tests run automatically after code changes: focused tests first, then the full configured suite.
- Keep regression coverage for every uncovered voice phrase, state transition, rule diagnostic, and subtle defect: assess uncovered risk rather than diff size, group new phrases and scenarios into existing parameterized tables instead of creating tiny standalone files, and skip new tests for genuinely non-functional edits or behavior already caught by existing checks.
- Prefer captured Alice ASR transcripts over invented synonyms.
- Captured ASR transcripts are test evidence, not public copy. Keep malformed recognizer output in regression tests or
  technical documentation; public site examples use correctly written player phrases.
- `asr_transcripts.outcome` records how the build deployed at the time routed the phrase, not how HEAD routes it. Read
  the corpus for what players say; re-measure routing through `route()` before concluding anything about today.
- `games.status = 'resigned'` is not a resignation count: starting a new game marks every older active game resigned
  (`GameRepository.resign_active_games`). Production analysis separates explicit resignations (a resign request) from
  replaced games. The player-facing completed-games counter includes both `finished` and `resigned` games.
- Never commit `.env`, credentials, Yandex tokens, certificates, databases, generated board images, or Stockfish binaries.

## Local verification

- On this workstation, do not launch Docker Desktop for local tests. Start the existing DBngin instance with
  `open -a DBngin`; Laravel Herd is not needed for the Python/FastAPI test suite.
- DBngin provides MariaDB 12.3 at `127.0.0.1:3307` with local user `root` and no password. MySQL 8.0.33 also runs
  on port 3306; do not use it for the database test suite. Keep the dedicated local database `test-yura-chess` on
  MariaDB and run tests with
  `YURA_CHESS_TEST_DATABASE_URL=mysql+pymysql://root@127.0.0.1:3307/test-yura-chess?charset=utf8mb4`
  and `YURA_CHESS_TEST_MARIADB_VERSION=12.3`.
- The local MariaDB 12.3 run is a compatibility smoke. Its test connections turn off
  `innodb_snapshot_isolation` to match MariaDB 11.4's locking behavior without changing DBngin globally.
  CI and release verification still require MariaDB 11.4;
  without the local version override, `test_database_matches_expected_mariadb_version` enforces 11.4. Never weaken
  or skip that assertion in committed tests.
- Keep `test-yura-chess` between runs. Test fixtures apply migrations and clear their tables for each test session.
  Never point tests at the development or production database.
- CI gates formatting as well as lint: run `ruff format --check .` next to `ruff check src tests`. A branch that passes
  only the linter still fails the `quality` job.

## Firebat

- Production webhook: `https://yurachess.ru/webhooks/alice`.
- `chess.waxim.ru` permanently redirects all requests to `yurachess.ru`.
- Host nginx owns TLS; the application exposes only a loopback port through an Incus proxy-device.
- Production secrets stay on Firebat with restrictive permissions.
- Production deploys require green CI, an immutable image, health checks, and the public webhook smoke. Backup and
  restore-smoke status is monitored separately and never blocks an application deploy.
- A webhook smoke request needs `session.user.user_id`; the deprecated `session.user_id` alone is answered with
  «Не удалось определить пользователя».
- Every turn after the first must echo the previous reply's `session_state` and `user_state_update` back in
  `request.state`, otherwise each request opens a new game and multi-turn behaviour cannot be observed.

<!-- devkit-toolkit:start -->
## devkit-toolkit

Enabled plugins define eligible conduct, not mandatory context. Follow the loading policy below only when the task
touches that plugin. Start from its index and open further documents only to resolve concrete layers, risks or decisions
raised by the target.

### devkit-core

- ~/.claude/agentic-devkit/plugins/core/conduct/overview.md

### devkit-frontend

- ~/.claude/agentic-devkit/plugins/frontend/conduct/overview.md

### devkit-css

- ~/.claude/agentic-devkit/plugins/css/conduct/overview.md
<!-- devkit-toolkit:end -->
