# Plan: Шахматы с Юрой — человечный игровой опыт

## Overview

Реализовать полный [продуктовый план человечного игрового опыта](../product/20260719-human-like-chess-experience.md): структурированную голосовую справку, расширенные фактические вопросы, сохраняемые предпочтения, режим тренера, сдержанные комментарии, разбор партии, PGN и голосовые задачи. Реализация остаётся модульным монолитом и расширяет существующие application/domain/storage/engine/presentation границы без отдельных сетевых сервисов и без LLM в шахматной логике.

Релиз создаётся целиком без постоянных пофазных feature flags. Production webhook во время реализации продолжает работать на текущем модерируемом immutable SHA. Новая версия разворачивается сначала только в локальном и staging-контуре, проходит обязательные E2E, затем выпускается одной версией после окончания модерации и отдельного подтверждения deploy.

## Context

Текущий код уже имеет `CommandRouter`, `ConversationService`, owner-scoped MariaDB repository, каноническую UCI-историю, идемпотентный replay Alice-запросов, bounded Stockfish pool, voice position speech, shell runner и экранную доску. Существующая справка — одна статическая строка в `src/yura_chess/application/conversation.py`; она не имеет тематической навигации и отдельных conversation/E2E тестов.

Новые разговорные состояния справки и постраничного разбора живут в Alice `session_state` и shell memory. Долговечные предпочтения, режим партии, контрольные точки анализа, каталог задач и попытки хранятся server-side и изолируются по `owner_key`. Каноническая партия по-прежнему определяется начальным FEN и UCI-ходами; вычисленные оценки, комментарии, PGN и изображения являются производными.

Stockfish получает отдельный read-only analysis contract с более коротким deadline, чем обычный ход. Анализ всегда выполняется вне DB-транзакции. Занятость и timeout не меняют игру, подсказку или попытку задачи. Легальность пользовательского хода определяет только `python-chess` и существующий voice resolver.

ECO-данные импортируются офлайн из `lichess-org/chess-openings` CC0. Задачи импортируются офлайн из Lichess puzzle database CC0. Runtime не обращается к этим внешним источникам.

Задачи выполняются dependency-first. Каждая задача должна завершаться focused tests. Полный набор из `Validation Commands`, включая обязательные E2E, запускается после последней реализации и до любого production deploy.

## Validation Commands

- `uv sync --all-extras`
- `uv run ruff check .`
- `uv run ruff format --check .`
- `uv run mypy src`
- `uv run pytest tests/application tests/voice tests/presentation tests/storage tests/engine`
- `uv run pytest tests/adapters tests/golden tests/e2e`
- `uv run pytest`
- `uv run alembic check`
- `docker compose config`
- `docker compose -f deploy/compose.staging.yml config`
- `uv run yura-chess-shell --script tests/e2e/fixtures/full_help_and_modes.txt --show-board --orientation white`
- `uv run yura-chess-shell --script tests/e2e/fixtures/full_help_and_modes.txt --show-board --orientation black`
- `YURA_CHESS_STAGING_URL=http://127.0.0.1:18081 uv run pytest tests/e2e/test_staging_webhook.py`

### Task 1: Реализовать тематическую голосовую справку

**Files:** Create `src/yura_chess/presentation/help_speech.py`; Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `tests/voice/test_move_resolver.py`, `tests/application/test_conversation.py`

- [x] Добавить типизированные разделы справки, команды общего меню, отдельных тем, полного каталога, навигации и выхода
- [x] Формировать короткие mode-aware ответы до игры, в обычной партии, в тренировке, после партии и в задаче
- [x] При активной справке обрабатывать «дальше», «назад» и «сначала» раньше позиционной пагинации
- [x] Гарантировать отсутствие изменений партии, ревизии, pending turn и попытки задачи
- [x] Добавить router и conversation тесты всех разделов, навигации, неизвестной темы и выхода
- [x] Mark completed

### Task 2: Передать состояние справки через Alice и shell

**Files:** Modify `src/yura_chess/adapters/alice/models.py`, `src/yura_chess/adapters/alice/webhook.py`, `src/yura_chess/cli.py`, `tests/adapters/test_alice_webhook.py`, `tests/test_cli.py`

- [x] Добавить ограниченное help topic/page состояние только в `session_state`, не в долговечный `user_state_update`
- [x] Проверить сериализацию, валидацию диапазонов, восстановление и очистку состояния справки
- [x] Добавить Alice multi-request и shell сценарии тематической и полной справки
- [x] Проверить лимиты text/TTS/state и отсутствие обязательной экранной информации
- [x] Mark completed

### Task 3: Добавить фактические вопросы о партии

**Files:** Create `src/yura_chess/presentation/game_facts.py`, `tests/presentation/test_game_facts.py`; Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `tests/application/test_conversation.py`

- [x] Реализовать ответы о цвете, номере хода, сыгранных полных ходах и снятых фигурах из канонической истории
- [x] Реализовать права и текущую доступность рокировки с конкретной причиной
- [x] Называть шах и атакующие фигуры, а также изменения последнего хода
- [x] Гарантировать одинаковые ответы после reload и отсутствие мутаций
- [x] Добавить естественные фразы и граничные позиции в focused tests
- [x] Mark completed

### Task 4: Сохранить пользовательские предпочтения

**Files:** Create `migrations/versions/0007_player_preferences.py`, `src/yura_chess/domain/preferences.py`, `src/yura_chess/storage/preferences_repository.py`, `tests/storage/test_preferences_repository.py`; Modify `src/yura_chess/storage/models.py`

- [x] Добавить owner-scoped row с подробностью, режимом добавленных TTS-пауз, стилем нотации, ориентацией доски и default mode
- [x] Зафиксировать defaults: normal detail, обычные паузы, обе клетки хода, orientation за сторону игрока и `game`; до выбора цвета использовать white
- [x] Добавить ограничения enum/value и одинаковые defaults на уровне домена, миграции и БД
- [x] Реализовать идемпотентное чтение/upsert без хранения Alice identifiers
- [x] Проверить миграцию, изоляцию владельцев и сохранение между сессиями
- [x] Mark completed

### Task 5: Применить предпочтения и команды реванша

**Files:** Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `src/yura_chess/presentation/move_speech.py`, `src/yura_chess/presentation/board_image.py`, `tests/application/test_conversation.py`

- [x] Добавить команды краткости, подробности, добавления/удаления пунктуационных пауз, стиля нотации и фиксированной экранной ориентации
- [x] Применять предпочтения ко всем подходящим ответам без изменения шахматного смысла
- [x] Не обещать управление физической скоростью Alice TTS: slow добавляет паузы, fast убирает только добавленные навыком паузы
- [x] Реализовать реванш тем же цветом, смену цвета и усиление следующей партии на 2 уровня с cap 20 и подтверждением результата
- [x] Не допускать распознавания команды настройки как шахматного хода
- [x] Проверить новую Alice-сессию, обе ориентации и наследование уровня
- [x] Mark completed

### Task 6: Импортировать компактный ECO-набор

**Files:** Create `scripts/import_lichess_openings.py`, `src/yura_chess/data/openings.tsv`, `src/yura_chess/data/openings.meta.json`, `tests/test_opening_import.py`

- [x] Добавить воспроизводимый offline importer компактного CC0 ECO-набора с зафиксированной версией источника
- [x] Проверять формат UCI-префиксов, ECO, названия дебюта и варианта до записи output
- [x] Сохранять source revision, license URL и детерминированный output hash
- [x] Проверить повторный импорт и идентичный результат без сетевого доступа runtime
- [x] Mark completed

### Task 6.5: Распознавать дебют и стадию партии

**Files:** Create `src/yura_chess/presentation/opening.py`, `tests/presentation/test_opening.py`; Modify `src/yura_chess/presentation/game_facts.py`, `tests/presentation/test_game_facts.py`

- [x] Распознавать наиболее длинный UCI-префикс и возвращать «дебют не определён» без влияния на игру
- [x] Реализовать документированную эвристику дебюта, миттельшпиля и эндшпиля
- [x] Покрыть неизвестные последовательности, ранний размен ферзей и граничные позиции стадии
- [x] Mark completed

### Task 7: Расширить Stockfish read-only анализом

**Files:** Create `src/yura_chess/domain/analysis.py`, `tests/engine/test_analysis.py`; Modify `src/yura_chess/engine/stockfish.py`, `src/yura_chess/settings.py`, `tests/engine/test_stockfish.py`

- [x] Добавить типизированный результат: score, mate distance, principal variation и упорядоченные candidates
- [x] Реализовать анализ на копии позиции через существующий bounded pool вне event loop и DB-транзакций
- [x] Добавить отдельный короткий deadline и контролируемые busy/timeout ошибки
- [x] Сохранить совместимость обычного `best_move` и восстановление повреждённого worker
- [x] Покрыть score perspective, mate, top-N, saturation, timeout и cancellation
- [x] Mark completed

### Task 8: Сохранить режим партии и состояние подсказки

**Files:** Create `migrations/versions/0008_training_mode.py`; Modify `src/yura_chess/domain/game.py`, `src/yura_chess/storage/models.py`, `src/yura_chess/storage/game_repository.py`, `tests/storage/test_game_repository.py`

- [x] Добавить режим `game`/`training` и ступень подсказки активной позиции
- [x] По умолчанию создавать честную обычную партию; default mode брать из preferences только при начале новой игры (storage: честный `GAME` по умолчанию + инъекция режима вызывающим; чтение preferences при старте новой игры — Task 10)
- [x] Обновлять режим и подсказку с revision/owner проверками
- [x] Сбрасывать подсказку после изменения позиции и сохранять её при replay того же запроса (storage доказывает сброс и идемпотентность set_hint_stage по значению; request replay проверяется в Task 10/E2E)
- [x] Проверить миграцию, reload, cross-user isolation и concurrent revision conflict
- [x] Mark completed

### Task 9: Добавить хранилище контрольных точек анализа

**Files:** Create `migrations/versions/0009_analysis_checkpoints.py`, `src/yura_chess/storage/analysis_repository.py`, `tests/storage/test_analysis_repository.py`; Modify `src/yura_chess/storage/models.py`

- [x] Хранить компактный checkpoint с game, ply, position hash, оценкой до/после хода, потерей с точки зрения пользователя и engine settings
- [x] Зафиксировать единые пороги: 50 сантипешек для неточности, 100 для ошибки и 200 для грубой ошибки; потерю или допуск форсированного мата считать грубой ошибкой (пороги и `classify_loss` живут в `domain/analysis.py`; качество не хранится столбцом, а выводится из потери)
- [x] Реализовать owner-scoped idempotent upsert/read и каскадное удаление с партией
- [x] Не считать отсутствие checkpoint ошибкой: повторный read-only анализ остаётся допустимым
- [x] Проверить reload, retention, concurrent upsert и отсутствие cross-user чтения
- [x] Mark completed

### Task 10: Реализовать тренировочные вопросы и предупреждения

**Files:** Create `src/yura_chess/application/training_service.py`, `tests/application/test_training_service.py`; Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `src/yura_chess/application/game_service.py`, `tests/application/test_conversation.py`

- [x] Реализовать включение/выключение тренера и предложение включить его при запросе совета в обычной партии
- [x] Реализовать словесную/числовую оценку, цель последнего хода, угрозу и до трёх кандидатов
- [x] Анализировать предложенный legal move на копии board; illegal/ambiguous обрабатывать существующим resolver/explainer
- [x] Реализовать четыре ступени подсказки и идемпотентное продвижение ровно на одну ступень
- [x] После принятого пользовательского хода в training запускать идемпотентный анализ вне DB-транзакции параллельно ответу движка; анализ не занимает последний свободный worker и никогда не задерживает ход, а готовый checkpoint доступен предупреждению и следующим вопросам
- [x] Реализовать «где я ошибся» как последний checkpoint с потерей не менее 100 сантипешек, а также предупреждение, «оставить мой ход» и «вернуть ход» без скрытой замены хода
- [x] Покрыть busy, timeout, replay и отсутствие мутаций UCI/revision/pending turn
- [x] Mark completed

### Task 11: Реализовать сдержанные комментарии

**Files:** Create `src/yura_chess/presentation/commentary.py`, `tests/presentation/test_commentary.py`; Modify `src/yura_chess/application/conversation.py`, `src/yura_chess/presentation/response_composer.py`, `tests/application/test_conversation.py`

- [x] Комментировать только шах, material swing, превращение, смену стадии, дебют или крупное изменение оценки
- [x] Добавить cooldown и запрет одинаковой категории на соседних ходах
- [x] В обычной игре использовать только rule-based факты; engine commentary разрешать только в training (потери приходят из checkpoints и пусты вне `GameMode.TRAINING`)
- [x] Учитывать detail preference и сохранять полный voice-only смысл (кратко — без комментария; ход и исход произносятся всегда)
- [x] Проверить тишину после обычных ходов и детерминированность после replay/reload
- [x] Mark completed

### Task 12: Сохранить состояние разбора партии

**Files:** Create `migrations/versions/0010_game_reviews.py`, `src/yura_chess/domain/review.py`, `src/yura_chess/storage/review_repository.py`, `tests/storage/test_review_repository.py`; Modify `src/yura_chess/storage/models.py`

- [x] Добавить owner-scoped review row с game id, текущим разделом, ply/page и timestamps
- [x] Проверять, что разбираемая партия завершена и принадлежит владельцу
- [x] Обновлять курсор идемпотентно и удалять review state каскадно с партией
- [x] Проверить reload, cross-user isolation, concurrent revision и очистку завершённого разбора
- [x] Mark completed

### Task 12.5: Реализовать постраничный разбор партии и PGN

**Files:** Create `src/yura_chess/application/review_service.py`, `src/yura_chess/presentation/pgn.py`, `tests/application/test_review_service.py`; Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`

- [x] Реализовать результат, перелом, главную ошибку, число ошибок и лучший практический ход по единым порогам 50/100/200 сантипешек
- [x] Для каждого пользовательского хода переиспользовать существующий checkpoint либо выполнить read-only анализ вне DB-транзакции и сохранить результат; при timeout вернуть честный частичный разбор с возможностью продолжить
- [x] Продолжать длинный разбор через server-side review state и восстанавливать выбранные game/ply после новой сессии
- [x] Реализовать подтверждённую тренировочную ветку из позиции перелома без изменения завершённой партии
- [x] Экспортировать standards-compliant PGN и читать ходы постранично голосом
- [x] Проверить PGN round-trip, interruption/resume и неизменность завершённой игры
- [x] Mark completed

### Task 13: Импортировать проверенный каталог задач

**Files:** Create `scripts/import_lichess_puzzles.py`, `src/yura_chess/data/puzzles.jsonl`, `src/yura_chess/data/puzzles.meta.json`, `tests/fixtures/lichess_puzzles_sample.csv`, `tests/test_puzzle_import.py`

- [x] Реализовать детерминированный offline importer CC0 задач с allowlist тем и диапазонов рейтинга
- [x] Проверять FEN, решение, мат в один/два и короткие forced trees через `python-chess`
- [x] Сохранять source PuzzleId, rating, themes, source version и license metadata
- [x] Исключить runtime download и недетерминированный Stockfish-generated expected move
- [x] Проверить повторный импорт и идентичный output hash
- [x] Mark completed

### Task 14: Добавить домен и хранилище задач

**Files:** Create `migrations/versions/0011_puzzles.py`, `src/yura_chess/domain/puzzle.py`, `src/yura_chess/storage/puzzle_repository.py`, `tests/storage/test_puzzle_repository.py`; Modify `src/yura_chess/storage/models.py`

- [x] Добавить каталог задач, owner-scoped puzzle profile с difficulty bucket и streak counters, а также attempts с текущим node, ошибками, подсказками, серией и статусом (каталог — packaged `puzzles.jsonl` через `domain/puzzle.py`, как ECO-набор; в БД только profile и attempts)
- [x] Зафиксировать rating buckets: low до 1400, medium 1401–1800, high от 1801; новый profile начинать с medium
- [x] Изолировать attempts от games и сохранить отдельные resume timestamps
- [x] Реализовать атомарное продвижение решения и идемпотентное replay-safe чтение/обновление (advance идемпотентен по значению, finish_attempt пишет attempt и profile одним flush)
- [x] Проверить cross-user isolation, reload, completion, abandon и concurrent attempt conflict
- [x] Mark completed

### Task 15: Реализовать голосовой режим задач

**Files:** Create `src/yura_chess/application/puzzle_service.py`, `tests/application/test_puzzle_service.py`; Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `tests/application/test_conversation.py`

- [x] Реализовать выбор случайной, тематической, mate-in-one/two и подходящей по сохранённому difficulty bucket задачи
- [x] Переиспользовать position speech, resolver, legality explanations и board image без мутации game rows
- [x] Обрабатывать correct alternative, forced opponent reply, legal-wrong, illegal и ambiguous move
- [x] Реализовать подсказки, объяснение решения, следующую задачу, серию и выход к партии
- [x] После трёх подряд чистых решений без ошибки/подсказки повышать bucket на одну ступень; после двух подряд неудач с показом решения или выходом после ошибочной попытки понижать его на одну ступень
- [x] Делать обновление bucket/streak и завершение attempt одной replay-safe атомарной операцией, не выходя за low/high
- [x] Различать resume prompt незавершённой задачи и незавершённой игры
- [x] Mark completed

### Task 16: Интегрировать новые режимы с Alice state и экраном

**Files:** Modify `src/yura_chess/adapters/alice/models.py`, `src/yura_chess/adapters/alice/webhook.py`, `src/yura_chess/presentation/board_image.py`, `tests/adapters/test_alice_webhook.py`, `tests/presentation/test_board_image.py`

- [x] Передавать только ограниченное conversation pagination состояние в `session_state`; долговечные identifiers хранить server-side
- [x] Рендерить game/training/puzzle board с правильной сохранённой ориентацией и последним применённым ходом
- [x] Добавить optional PGN/help cards без обязательной информации только на экране
- [x] Проверить лимиты Alice response/state, screen/no-screen и image API fallback
- [x] Mark completed

### Task 16.5: Синхронизировать итоговый каталог справки

**Files:** Modify `src/yura_chess/presentation/help_speech.py`, `src/yura_chess/application/conversation.py`, `tests/application/test_conversation.py`

- [x] Добавить в справку все фактические вопросы, preferences, training, review/PGN и puzzle команды, реализованные в Tasks 3–16
- [x] Для недоступной в текущем состоянии команды объяснять требуемый режим или следующий шаг, не рекламируя несуществующие возможности
- [x] Проверить, что каждая публичная категория команд представлена ровно в одном разделе и полный каталог остаётся постраничным
- [x] Повторно доказать отсутствие мутаций game/revision/pending turn/review/puzzle attempt при любой навигации справки
- [x] Mark completed

### Task 17: Подготовить документацию и staging-контур

**Files:** Modify `README.md`, `deploy/README.md`, `deploy/compose.staging.yml`; Read `deploy/compose.production.yml`

- [x] Документировать все голосовые возможности и help topics без скрытых обязательных команд
- [x] Обновить staging конфигурацию, migration order и отдельную тестовую identity/DB
- [x] Оставить production compose и текущий immutable SHA без изменений
- [x] Документировать staging deploy/rollback и безопасную очистку тестовых данных
- [x] Mark completed

### Task 18: Добавить полный автоматический E2E-набор

**Files:** Create `tests/e2e/test_alice_sessions.py`, `tests/e2e/test_modes.py`, `tests/e2e/test_staging_webhook.py`, `tests/e2e/fixtures/full_help_and_modes.txt`; Modify `tests/golden/test_full_games.py`

- [x] Прогнать полный жизненный цикл: справка, обычная игра, preferences, training, commentary, review, PGN и puzzles
- [x] Проверить отдельные Alice JSON-сессии с экраном и без экрана, restart/resume и повтор каждого mutation request
- [x] Проверить cross-user isolation, конфликт fingerprint, pending engine turn, pool saturation и analysis timeout
- [x] Прогнать shell fixture с white/black orientation и доказать отсутствие обязательной Alice/UI зависимости
- [x] Параметризовать staging webhook suite через `YURA_CHESS_STAGING_URL`, чтобы запускать его через защищённый SSH tunnel к Firebat loopback без публичного staging hostname
- [x] Mark completed

### Task 18.5: Собрать и развернуть immutable staging-образ

**Files:** Read `.github/workflows/publish.yml`, `deploy/deploy.sh`, `deploy/compose.staging.yml`, `deploy/README.md`, `deploy/INFRASTRUCTURE.md`

- [x] Убедиться, что worktree чист и текущий git SHA содержит весь реализованный план; использовать полный SHA как immutable tag (`75aa59a7e57f6c3554ea94e4b67c0d349f4112f5`)
- [x] Через ручной запуск `publish.yml` собрать и отправить `ghcr.io/blaryxoff/yura-chess:<full-sha>` без mutable tags; digest `sha256:2816e348cf346f1a17b1b88331d4fa0caf1c62e82500f21f83e51d4d32d311fa`
- [x] На Firebat выполнить `deploy/deploy.sh staging "$TAG"`; release migration `0006 → 0013`, container health и `/health/ready` успешны
- [x] Подтвердить запущенный SHA, Alembic `0013 (head)` и реальный bounded Stockfish pool `2/2 workers`
- [x] Через SSH tunnel к `127.0.0.1:8081` выполнить staging webhook suite: 4 passed; real Stockfish sequential max 1.119 s, concurrent max 1.082 s
- [x] Проверить, что production current image и ready webhook не изменились: production остался на `40a85c9c99a6aaf8ab2e39c5016c63305a508614`
- [x] Mark completed

### Task 19: Выполнить release verification и записать E2E-отчёт

**Files:** Create `docs/qa/20260719-human-like-experience-e2e.md`; Read `pyproject.toml`, `alembic.ini`, `docker-compose.yml`, `deploy/compose.staging.yml`

- [x] Выполнить все `Validation Commands` без пропуска полного `tests/e2e` (повторный gate после review: 883 passed, 4 staging-only skipped; локальные MariaDB, CLI и real Stockfish проверки зелёные)
- [x] Записать команды, окружение, результаты, длительности и известные ограничения в QA report (`docs/qa/20260719-human-like-experience-e2e.md`)
- [x] Зафиксировать ручной real-device checklist как дополнительный gate, не заменяющий автоматический E2E
- [x] Не выполнять production deploy без отдельного подтверждения после окончания модерации (deploy не выполнялся; `deploy/compose.production.yml` не изменялся)
- [x] Mark completed

### Task 20: Закрыть findings глубокого review перед staging

**Files:** Modify application, storage, Alice adapter, migrations, focused tests and release docs

- [x] Сделать puzzle claim/effect/reply одной транзакцией, сохранить точный terminal replay и сериализовать profile updates по owner
- [x] Исправить case-sensitive Lichess PuzzleId, deterministic resume indexes и database-managed `updated_at`
- [x] Убрать analysis из критического пути хода, зарезервировать worker для реальных ходов и анализировать на фиксированном уровне 20
- [x] Исправить puzzle routing/repeat/skip, board-orientation collisions, en passant/capture speech и персональный счёт ходов
- [x] Сделать partial review честным, long PGN явно сокращённым, review resume детерминированным и branch доступным только после полного анализа
- [x] Ограничить Alice state по UTF-8 bytes, подписать confirmations на следующий message id и преобразовать revision races в голосовой retry
- [x] Добавить retention для derived analysis/review state и синхронизировать справку с реальными командами
- [x] Повторно выполнить static checks, полный MariaDB suite и shell fixtures последовательно и конкурентно в обеих ориентациях (883 passed, 4 staging-only skipped; все четыре shell-прогона exit 0)
- [x] Добавить один bounded retry только для MariaDB deadlock 1213 в новой транзакции при первой записи preferences и puzzle profile; прочие DB errors не повторять
- [x] Опубликовать immutable full-SHA image и развернуть его только в staging
- [x] Выполнить staging webhook E2E и real Stockfish latency checks через SSH tunnel
- [x] Подтвердить Alembic `0013`, два Stockfish workers и неизменность production
- [x] Mark completed

### Task 21: Добавить долговечную статистику использования и публичный dashboard

**Files:** Create migration, usage repository, dashboard presentation and focused tests; Modify Alice adapter, request recording, nginx and operations docs

- [x] Сохранять бессрочно только псевдонимные ключи request/user/session, timestamp и признак `real`/`test`, не продлевая хранение payload или текста команд
- [x] Backfill существующие replay-записи и распознавать production smoke по выделенным `deployed-*` идентификаторам до хеширования
- [x] Показывать на главной странице перед разделом конфиденциальности агрегаты реальных пользователей по умолчанию и динамику за месяц/год/всё время без раскрытия идентификаторов. **Вкладки test/all не реализованы намеренно:** публичная страница показывает только `real`, а служебный трафик виден операторам в БД. Публиковать счётчики автоматических проверок на витрине смысла нет.
- [x] Сделать главную канонической индексируемой страницей с метаданными, structured data, robots.txt и sitemap.xml без дублей от фильтров статистики
- [x] Пропустить route через host nginx, включить analytics-таблицы в backup/restore проверки и документировать семантику метрик
- [x] Добавить focused migration/storage/HTTP tests, выполнить browser QA и production release только через immutable image и green verification. Browser QA пройдена через chrome-devtools MCP: клавиатурная работа тултипа, Escape без потери фокуса, отсутствие горизонтального скролла, доступность данных графика таблицей. Релизы идут через immutable image и `deploy/deploy.sh`.
- [x] Mark completed

### Task 22: Добавить звуковые сигналы и голосовую настройку

**Files:** Create migration and preview audio assets; Modify preferences, command routing, conversation presentation, settings and focused tests

- [x] Добавить короткие сигналы начала партии/задачи, хода, шаха, мата и победы/решённой задачи через Alice TTS `<speaker>` без потери голосового смысла
- [x] Озвучивать каждый полуход ответа собственным сигналом: ход игрока звучит в начале, ход движка — на словах «Мой ход». Для каждой половины выбирается самый значимый сигнал: победа, мат, шах, ход; «начало» звучит только тогда, когда в ответе не прозвучал ни один ход
- [x] Сохранить owner-scoped настройку, включённую по умолчанию, и распознавать «включи звуки» / «выключи звуки» раньше шахматного хода
- [x] Разрешить подменить встроенные Alice sounds на загруженные custom sound IDs через environment settings
- [x] Сгенерировать отдельные MP3-превью и общий демо-файл, проверить длительность/уровни и focused tests
- [x] Добавить end-to-end shell и Alice JSON-сценарии для всех пяти сигналов, replay и выключения/повторного включения звуков
- [x] Подготовить production masters из исходных WAV/OGG, загрузить их в Yandex Dialogs и проверить пять custom IDs в staging
- [x] Mark completed

### Task 23: Сделать отзывы доступными с сайта и голосом и измерять обращения

**Files:** Modify website, routes, command routing, conversation, webhook, usage storage and nginx; Create review engagement migration, repository, operator report and focused tests.

- [x] Добавить постоянные ссылки и `/reviews` с доступными инструкциями для Dialogs и отдельно для отзывов на сайт в Яндекс Браузере
- [x] Распознавать «Где оставить отзыв?» и «Не проси отзывы» без изменения партии, задачи или ожидаемого подтверждения
- [x] Предлагать отзыв после завершённой партии или трёх чистых задач на экранных и голосовых устройствах; не более двух просьб с интервалом 30 дней и с постоянным отказом
- [x] Считать идемпотентные просьбы и запросы перехода отдельно от вручную наблюдаемых опубликованных оценок и текстовых отзывов
- [x] Проверить миграцию, focused tests, полный локальный набор и доступность новых страниц в браузере
- [x] Mark completed

### Task 24: Уточнить иерархию и оформление страницы отзывов

**Files:** Modify website presentation and its focused tests.

- [x] Перенести ссылку отзывов в конец меню, добавить отступ перед CTA и отдельную строку названия навыка на широком экране
- [x] Убрать со страницы отзывов повторные указания открыть текущий сайт; оставить голосовую инструкцию внутри навыка
- [x] Убрать редакторское «Отдельно:» из заголовка отзывов о сайте
- [x] Проверить desktop/mobile layout, focused tests и полный локальный набор
- [x] Mark completed

### Task 25: Привести страницу отзывов к шаблону остальных инструкций

**Files:** Modify website presentation, review speech and focused tests.

- [x] Заменить специфические CSS правила страницы на общий header, hero-actions, launch-action и одну article panel как в `/how-to-play`
- [x] Использовать общие заголовки шагов и согласовать короткую надпись CTA с голосовой инструкцией
- [x] Проверить reference/mobile/desktop layout и тесты
- [x] Mark completed

### Task 26: Ответить на повторный запуск уже открытого навыка

**Files:** Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `tests/voice/test_move_resolver.py`, `tests/application/test_conversation.py`.

- [x] Распознавать захваченную команду «запусти навык шахматы с юрой» с необязательным «давай» и существующей обработкой обращения к Алисе
- [x] Сообщать, что навык уже открыт, и произносить следующий допустимый шаг с учётом текущего контекста
- [x] Сохранять UCI-историю, ревизию, pending turn, подтверждение, уточнение, справку, разбор и попытку задачи; не создавать партию и не запускать движок
- [x] Проверить отсутствие партии, активную и завершённую партию, ход движка, задачу, справку, разбор, pending-подтверждение, replay и соседние команды
- [x] Mark completed

**Delivery:** После локальных проверок обязательны MariaDB 11.4 CI, immutable image, health checks и public webhook smoke.

### Task 27: Распознать точный синоним повторного запуска

**Files:** Modify `src/yura_chess/application/command_router.py`, `tests/voice/test_move_resolver.py`, `tests/application/test_conversation.py`.

- [x] Добавить захваченную фразу «включи навык шахматы с юрой» в существующий skill_launch без расширения на другие названия и составные команды
- [x] Проверить голосовой ответ, replay и сохранение всех 11 контекстов Task 26
- [x] Проверить отрицания, другие названия навыков и соседние команды музыки
- [x] Mark completed

### Task 28: Уточнять неоднозначное «назад» вне постраничной навигации

**Files:** Modify `src/yura_chess/application/command_router.py`, `src/yura_chess/application/conversation.py`, `tests/voice/test_move_resolver.py`, `tests/application/test_conversation.py`, `tests/e2e/test_alice_sessions.py`; Create `docs/qa/20261029-conversation-intelligence.md`.

- [x] Сохранить приоритет предыдущей страницы справки и разбора, включая одновременно открытую задачу
- [x] В обычной партии предложить явный выбор отмены хода или продолжения; в задаче, подтверждении и уточнении назвать контекстную команду
- [x] Сохранить историю UCI, ревизию, pending turn, попытку задачи и ожидающие действия до явной команды; проверить replay
- [x] Проверить Alice JSON с экраном и без экрана для обоих изменений; исследовать разрыв записей без изменения production
- [x] Mark completed

### Task 29: Кэшировать закрытые периоды публичной статистики

**Files:** Modify `src/yura_chess/storage/usage_repository.py`, `src/yura_chess/storage/models.py`, database fixtures and deployment documentation; add a migration and focused cache integration tests.

- [x] Хранить историческую часть каждого отчёта в disposable MariaDB cache; перестраивать раз в московские сутки и сохранять при перезапуске приложения
- [x] Обновлять только сегодняшний вклад и текущий bucket графика; исключать ранее учтённых пользователей, сессии и партии из distinct-приращений
- [x] Считать завершённые партии по актуальным статусам; документировать задержку исторических исправлений до следующего суточного пересчёта
- [x] Проверить точность относительно uncached query, границы Москвы, повторные запросы, разные источники, перезапуск и отсутствие повторной исторической агрегации
- [x] Пройти focused/full tests, Ruff, mypy и Alembic check
- [x] Mark completed

### Task 30: Устранить повторное сканирование истории в chart queries

**Files:** Modify `src/yura_chess/storage/usage_repository.py` and focused query-plan regression tests.

- [x] Заменить коррелированные проверки истории на групповые first-action/session aggregates для активных владельцев и сессий выбранного периода
- [x] Проверить отсутствие dependent subqueries в chart EXPLAIN и точность новых/вернувшихся пользователей после старых неклассифицированных запросов
- [x] Сравнить cold/warm reports с предыдущим релизом на production data в изолированном процессе с лимитом SQL 5 секунд и rollback cache writes
- [x] Пройти полный локальный набор, Ruff и mypy
- [x] Mark completed

**Delivery:** MariaDB 11.4 CI и immutable image build обязательны. До переключения приложения прогреть cache one-shot процессом из candidate image, затем проверить public webhook и сайт.

### Task 31: Распознать просьбу «повтори ещё раз»

- [x] Направить захваченную фразу в `repeat_reply` и проверить маршруты повтора хода, позиции, задачи и медленного ответа
- [x] Добавить «ещё раз повтори», «повторите», «можно повторить», «повтори пожалуйста» из ASR и близкие явные формулировки
- [x] Проверить голосовой ответ без экрана, отсутствие предыдущего ответа, подтверждение, справку и открытую задачу
- [x] Проверить повторную доставку запроса и сохранение состояния и UCI-истории

### Task 32: Настроить силу игры на шкале 0–20

- [x] Применять выбранный уровень к каждому ответному ходу, включая эндшпиль. Уровень 20 использует полный бюджет хода.
- [x] На уровнях 0–19 оценивать до восьми ходов одним поиском Stockfish с лимитами глубины 8 и времени 180 мс внутри бюджета хода.
- [x] Из последней завершённой итерации выбирать ход с наибольшей положительной потерей оценки в пределах лимита уровня. Если такого хода нет, играть лучший из оценённых ходов. При отсутствии завершённой итерации использовать `bestmove`.
- [x] Вычислять лимит как `floor(1000 × (20 − уровень)² / 400)`, умноженный на коэффициент от 0,2 до 1, полученный из SHA-256 FEN, с округлением вниз. Для одной позиции коэффициент общий на всех уровнях.
- [x] Проверить различие уровней 7 и 8 на одинаковых оценках, выбор более слабого хода и отбрасывание неполной итерации. Замерять фактическую силу по дебюту, миттельшпилю и эндшпилю через [скрипт сравнения](../../../scripts/benchmark_playing_strength.py).

### Task 33: Задача дня на слух

- [x] Добавить отдельную команду «задача дня» с общей позицией на мат в один ход до полуночи по Москве.
- [x] Сохранить попытку, повтор ответа и изоляцию партии. Проверить обе команды после запуска без экрана.
- [x] Обновить голосовую справку, сайт и материалы для публикации после релиза.

### Task 34: Расширить задачи дня и поощрять серии

- [x] Подготовить отдельную подборку из 1 000 позиций на мат в один ход с проверкой голосовых решений.
- [x] Поощрять серии самостоятельных решений и считать последовательные московские дни отдельно.
- [x] Исключить зачёт после подсказки или просмотра решения, в том числе при повторном открытии.

### Task 35: Сравнение дневных серий и страница задач

- [x] Назвать длину серии и число реальных игроков со строго более длинной серией.
- [x] Озвучить зачёт каждого дня разными фразами и сохранить поощрения за длинные серии.
- [x] Обновить страницу задач, счётчик уникальных задач, команды и правила. Проверить локально.

### Task 36: Предупредить о потере серии до подсказки

- [x] Объяснить на сайте и в голосовой справке, когда прерывается дневная серия.
- [x] Запросить подтверждение до первой подсказки или решения в зачётной задаче дня.
- [x] Проверить отказ, согласие, повтор, смену задачи и отсутствие лишних вопросов в тренировке.

### Task 37: Сократить реплики в задаче дня

- [x] Сократить предупреждения, ответы о серии и реплики после решения.
- [x] Упростить правила и примеры команд на сайте и в справке. Сохранить голосовое описание позиции.

### Task 38: Разделить задачу дня и тренировку

- [x] Исключить пересечения позиций и закрепить порядок задач дня независимо от порядка строк импорта.
- [x] Разрешить повторные самостоятельные попытки до полуночи. Не менять профиль тренировки в задаче дня.
- [x] Исправить подсказки, повторный запрос, переход к новой задаче, смену суток, отрицания и устаревшие подтверждения.
- [x] Согласовать справку и публичные тексты с правилами. Проверить голос, счётчики, календарь и обе страницы локально.

### Task 39: Личная статистика и одна дневная серия

- [x] Отвечать на «моя статистика» числом партий, исходами, личными ходами, решёнными задачами и дневной серией.
- [x] Сохранить внутренний подбор сложности тренировки, озвучивать только дневную серию и число игроков впереди.
- [x] Проверить разные формулировки, повторные решения, изоляцию игроков и локальные страницы.

### Task 40: Повтор задачи дня без зачёта

- [x] Сократить вступление и предупреждать о потере серии только до первой принятой подсказки.
- [x] Разрешить повтор решённой задачи без изменения результата, серии, статистики и сложности.
- [x] Закрывать старые задачи после полуночи по Москве, включая повторы и отложенные подтверждения.

## Verification notes

Task 40: 2 904 теста прошли на MariaDB 12.3, 26 проверок опубликованной версии пропущены.
Проверены повтор без зачёта, подсказки, сохранение результата и переход через полночь по Москве.
Ruff, форматирование, mypy и Alembic check прошли. В Chrome проверены /puzzles и /commands
на 390×844 и 1440×900. Физическая колонка и production не использовались.

Task 39: 864 целевых теста прошли. Полный набор на MariaDB 12.3 — 2 894 прошли, 26 проверок
опубликованной версии пропущены. Ruff, форматирование, mypy и Alembic check прошли.
Миграция 0030 применена локально. В Chrome проверены главная, /puzzles и /commands на 390×844
и 1440×900. Голосовые ответы проверены через локальный webhook без физической колонки.
Исторические решения, перезаписанные до 0030, восстановить по текущей попытке нельзя.

Task 38: 2 836 тестов прошли на локальной MariaDB 12.3, 26 проверок опубликованной версии пропущены.
Проверены повторная попытка после ошибки, одновременные запросы подсказки и хода, смена даты и
сохранение тренировочной сложности. Проверены все 1 000 голосовых описаний с паузами и звуком,
разделение каталогов и наличие расписания в wheel. Ruff, форматирование, mypy и Alembic check прошли.
Для локального приложения применена миграция 0029. Страницы /puzzles и /commands открыты в Chrome
на 390×844 и 1440×900. На физической колонке проверка не проводилась. Production не изменялся.

Task 37: 2 752 теста прошли на MariaDB 12.3, 26 проверок опубликованной версии пропущены.
Ruff, форматирование и mypy прошли. После финальной правки текста сайта повторно прошли
89 тестов сайта и справки. Текст проверен на локальных /puzzles и /commands.

Task 36: 272 целевых теста прошли. Полный набор на MariaDB 12.3 — 2 752 прошли, 26 проверок
опубликованной версии пропущены. Ruff, форматирование и mypy прошли. Локальные /puzzles и /commands
проверены в Chrome на 390×844 и 1440×900. Подтверждение, отказ и повтор проверены через локальный
Alice webhook без экрана. На физической колонке проверка не проводилась. Production не изменялся.

Task 35: 258 focused tests, полный набор на MariaDB 12.3 — 2 738 прошли и 26 пропущены
(проверки опубликованной версии). Ruff, форматирование, mypy и Alembic check прошли.
Локальный webhook проверен с повтором запроса и изменением числа игроков впереди.
Страница /puzzles проверена в Chrome на 390×844 и 1440×900, горизонтальной прокрутки нет.
Миграция 0028 добавляет индекс для сравнения серий. Production не изменялся.

Task 34: проверены все 1 000 решений голосовыми координатами, повтор после подсказки и показа решения,
возврат после пропуска дня, смена года и поощрения. В wheel проверены оба каталога и метаданные дневной
подборки. MariaDB 12.3 — 2 721 тест прошёл, 26 проверок опубликованной версии пропущены.
Ruff, форматирование и mypy прошли. Выпуска и рассылки не было.

Task 33: на MariaDB 12.3 прошли 2703 теста, пропущены 26 проверок опубликованной версии без
`YURA_CHESS_DEPLOYED_URL`. Ruff, проверка формата, mypy и Alembic check прошли. Проверены обе команды
после голосового запуска через локальный webhook, повтор запроса, смена даты по Москве и решения всех
43 позиций голосовыми координатами. Проверки на физической колонке, CI с MariaDB 11.4 и выпуск ещё предстоят.

Task 32: `uv run python scripts/benchmark_playing_strength.py /usr/games/stockfish` сравнивает все 21 уровень со старым прямым `Skill Level` на 24 позициях. Судью можно указать через `--judge`. На локальной сборке Stockfish 15.1 с судьёй Stockfish 19 средняя потеря уровня 5 составила 199 сантипешек против 29 у прежнего уровня 5, в эндшпиле — 268 против 7. Потеря на одной позиции ограничена 1000 сантипешками при расчёте среднего. Значения могут меняться между запусками из-за поиска с лимитом времени и случайного выбора хода в старой реализации. Новый уровень 5 также проиграл прежнему все четыре партии Stockfish 15.1 с бюджетом 1 с на ход. Две партии начались из испанской партии после 3...a6, две из ферзевого гамбита после 3...Nf6. В каждой паре движки менялись цветами.

Task 31: до исправления упали 9 сценариев новой фразы. После исправления прошли 86 целевых проверок и полный локальный набор на MariaDB 12.3 (2575 passed, 26 skipped). Голосовой Alice JSON-тест подтвердил повтор ответа и сохранение UCI-истории при повторной доставке.

Task 31, варианты: за 30 дней в ASR нашлись «ещё раз повтори» (7 запросов), «повторите» (4), «можно повторить» и «повтори пожалуйста» (по одному). До расширения упали 27 проверок, после прошли 123 целевые проверки и полный локальный набор на MariaDB 12.3 (2612 passed, 26 skipped).

Task 30: первый deploy Task 29 был откачен на прежний проверенный image digest после обнаружения chart query длительностью более 110 секунд; схема 0022 сохранена. Website и readiness восстановлены. Регрессия воспроизведена EXPLAIN-тестом (dependent subquery), после исправления focused storage suite — 39 passed; полный локальный набор — 2556 passed, 26 skipped, Ruff/format и mypy прошли. Изолированная проверка на реальных данных MariaDB 11.4: all-time cold 5.336 с / warm 2.714 с, rolling-month cold 5.832 с / warm 0.458 с; все totals/chart совпадают с предыдущим release, cache writes откачены. Исходная синтетическая нагрузка Task 29 не воспроизводила production query plan.

Task 29: 21 focused cache/migration tests прошли, полный набор на локальной MariaDB 12.3 — 2555 passed, 26 skipped. Ruff lint/format, mypy и Alembic check прошли. Миграция 0022 проверена через downgrade/upgrade; восстановление foreign-key index учтено. На синтетических 135000 запросах полный отчёт — 6.044 с, построение cache — 6.019 с, повторный отчёт в новой DB session — 0.265 с (22.8×), totals и chart совпадают. Исторические исправления допускают задержку до следующего московского суточного пересчёта. Production не изменялся; MariaDB 11.4 CI, immutable image и deploy остаются release-проверками.

Tasks 27–28: сначала воспроизведены 6 падений для отсутствующего синонима и 8 для «назад». Итоговые focused tests: 122 passed; полный локальный набор на MariaDB 12.3: 2536 passed, 26 skipped (opt-in deployed smoke). Ruff lint/format, mypy и Alembic check прошли. Проверены 11 контекстов повторного запуска, отсутствие мутаций и replay, Alice с экраном/без экрана и реальное листание разбора при открытой задаче. Расследование разрыва и план измерения после релиза: `docs/qa/20261029-conversation-intelligence.md`. Production не изменялся; MariaDB 11.4 и image build остаются release/CI-проверками.

Task 26: 31 новый сценарий проверяет узкую маршрутизацию и отсутствие мутаций в 11 разговорных контекстах. Focused tests: 1558 passed; полный локальный набор на MariaDB 12.3: 2498 passed, 26 skipped (opt-in deployed smoke). Ruff lint/format и mypy прошли. MariaDB 11.4 и Docker image проверяются в CI до deploy.

Task 25: `/reviews` использует общий header, hero-actions, launch-action и одну article panel как `/how-to-play`; отдельные CSS правила удалены. Computed styles совпали на ширинах 390 и 1440 px, horizontal overflow отсутствует, отступ CTA — 30 px. Focused presentation/health tests: 49 passed, 2 skipped; voice/review/speech tests: 128 passed, 39 skipped (DB-dependent cases проверяются в CI). Ruff lint/format и mypy прошли.

Task 24: layout проверен на ширинах 390, 901, 1024 и 1440 px без горизонтального overflow; CTA получил отступ 32 px, название навыка занимает отдельную строку от 901 px. Focused tests: 49 passed, 2 skipped; полный локальный набор: 2453 passed, 26 skipped и ожидаемый fail проверки MariaDB на локальном MySQL. Ruff lint/format и mypy прошли.

Task 23: focused tests, Ruff lint/format, mypy и проверка Alembic прошли. Полный локальный набор: 2453 passed, 26 skipped; единственный fail — ожидаемая проверка `test_database_is_mariadb_11_4` на локальном MySQL 8.0.33. Проверка MariaDB 11.4 остаётся обязательной в CI. Browser QA проверил `/`, `/reviews`, `/commands` на 390×844 и 1440×900, реальные переходы, фиксированный redirect и независимые агрегаты: 19/20 пунктов прошли, дефектов не подтверждено. В пункте 20 блокирована только очистка общего Chrome/MCP/profile из-за неоднозначного владения процессами; тестовые вкладки закрыты или восстановлены. Собственный сервер остановлен, disposable DB удалена. Production deploy в эту задачу не входит.

После каждой задачи запускаются focused tests затронутого слоя. После Task 19 обязательны все команды из `Validation Commands`; staging-команда выполняется через активный SSH tunnel, а пропуск `tests/e2e` недопустим. Для тестов storage и миграций используется MariaDB, а не SQLite. Fake engine допустим в unit tests, но staging smoke должен использовать реальный bounded Stockfish pool.

E2E должен доказать отсутствие мутаций от справки, фактических вопросов, анализа предполагаемого хода, подсказки при replay, разбора и legal-wrong puzzle moves. Для каждого mutation flow проверяются точный replay и конфликтующий fingerprint. Alice screen card всегда считается необязательной; аналогичный no-screen ответ обязан содержать полный смысл.

Ralphex не разворачивает новый код в production. Staging использует отдельную БД/identity и доступный только через Firebat loopback HTTP endpoint; автоматический клиент подключается к нему через защищённый SSH tunnel. Production продолжает обслуживать модерируемый релиз до отдельного пользовательского решения после завершения плана.

## Risks / open questions

Главный технический риск — превышение 4,5-секундного Alice webhook budget при анализе. Короткий analysis deadline, bounded pool, отсутствие DB-транзакции во время Stockfish и контролируемый fallback обязательны во всех training/review путях.

Главный state-риск — пересечение обычной партии, справки, разбора и задачи. Долговечные сущности разделяются server-side; `session_state` несёт только ограниченную навигацию, а каждый сервис проверяет владельца и тип активного сценария.

Главный продуктовый риск — избыточные комментарии. Комментарии ограничиваются белым списком значимых событий, cooldown и detail preference; тихий ход по умолчанию остаётся без комментария.

Лицензионный риск закрыт использованием CC0 источников Lichess с зафиксированной версией и метаданными происхождения. Блокирующих открытых вопросов для реализации нет.

## Task 22 — Голосовая справка по правилам шахмат

**Status:** completed 2026-07-30

**Evidence:** продуктовый анализ выявил `10` обращений от `10` пользователей в общем кластере правил, из них `8` не распознаны; на текущем релизе сохраняются `9` обращений от `7` пользователей.

**Implementation:**

- `src/yura_chess/presentation/help_speech.py`
  - добавить `HelpTopic.RULES` и отдельный постраничный раздел;
  - покрыть цель игры, шах/мат, ходы фигур, рокировку, превращение, взятие на проходе и пат;
  - распознавать морфологические варианты правил и обучения только при явном слове с основой `шахмат`.
- `src/yura_chess/application/command_router.py`
  - направлять общие вопросы о правилах в `CommandKind.HELP` до распознавания ходов;
  - не перехватывать команды начала игры, platform/device intents и нешахматные правила.
- `tests/presentation/test_help_speech.py`
  - проверить содержание всех страниц и лимиты Alice/TTS.
- `tests/voice/test_move_resolver.py`
  - проверить естественные формулировки и отрицательные маршрутизационные примеры.
- `tests/application/test_conversation.py`
  - проверить меню, выбор раздела, пагинацию, replay safety и отсутствие изменения партии.

**Acceptance:**

- [x] Общие запросы о правилах открывают раздел «правила».
- [x] Раздел доступен из меню и по фразе «справка про правила».
- [x] Все заявленные основы шахмат покрыты короткими голосовыми страницами.
- [x] Просмотр справки не меняет игру и повтор запроса идемпотентен.
- [x] Соседние intents не перехватываются.
- [x] Ответы проходят лимиты Alice text/TTS.
