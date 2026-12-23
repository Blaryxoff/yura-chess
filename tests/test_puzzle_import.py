"""The puzzle importer is offline and reproducible: same source, same bytes.

Every test reads the committed sample instead of the 300 MB Lichess dump; the
dump is only ever used to regenerate the shipped catalogue by hand.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import chess
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "import_lichess_puzzles.py"
SAMPLE = ROOT / "tests" / "fixtures" / "lichess_puzzles_sample.csv"
VERSION = "2026-07"


def load_importer() -> ModuleType:
    spec = importlib.util.spec_from_file_location("import_lichess_puzzles", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # `scripts/` is not a package, and `@dataclass` needs the module in `sys.modules` to resolve annotations.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


importer = load_importer()


def run(output_dir: Path, source: Path = SAMPLE, per_theme_and_bucket: int = 2) -> list[dict[str, object]]:
    importer.import_puzzles(source, VERSION, output_dir, per_theme_and_bucket)
    lines = (output_dir / "puzzles.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def rewrite_sample(directory: Path, puzzle_id: str, **overrides: str) -> Path:
    """Copy the sample with one row edited, so a single defect can be isolated."""
    path = directory / "source.csv"
    with SAMPLE.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        if row["PuzzleId"] == puzzle_id:
            row.update(overrides)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=importer.HEADER)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_a_valid_row_keeps_the_whole_line_including_the_forced_reply(tmp_path: Path) -> None:
    puzzles = {p["id"]: p for p in run(tmp_path / "out")}

    assert puzzles["BBbb02"]["moves"] == ["g8f8", "c4f4", "f8g8", "e1e8"]
    assert puzzles["BBbb02"]["rating"] == 1600
    assert puzzles["BBbb02"]["themes"] == ["mateIn2", "short"]


def test_each_puzzle_lands_in_its_rating_bucket(tmp_path: Path) -> None:
    puzzles = {p["id"]: p for p in run(tmp_path / "out")}

    assert puzzles["AAaa01"]["bucket"] == "low"
    assert puzzles["EEee05"]["bucket"] == "medium"
    assert puzzles["DDdd04"]["bucket"] == "high"


def test_the_catalogue_is_ordered_by_puzzle_id(tmp_path: Path) -> None:
    ids = [p["id"] for p in run(tmp_path / "out")]

    assert ids == sorted(ids)


@pytest.mark.parametrize(
    ("puzzle_id", "why"),
    [
        ("FFff06", "no allowlisted theme"),
        ("GGgg07", "rating outside every bucket"),
        ("HHhh08", "illegal move in the line"),
        ("IIii09", "unparsable FEN"),
        ("JJjj10", "mateIn1 that does not mate"),
        ("KKkk11", "line ending on an opponent reply"),
    ],
)
def test_an_untrustworthy_or_unwanted_row_is_left_out(tmp_path: Path, puzzle_id: str, why: str) -> None:
    ids = {p["id"] for p in run(tmp_path / "out")}

    assert puzzle_id not in ids, why
    assert ids, "the rest of the sample must still import"


def test_a_solution_longer_than_the_voice_limit_is_left_out(tmp_path: Path) -> None:
    long_line = " ".join(["e8d8", "g1f3", "d8c8", "f3g1", "c8b8", "g1f3", "b8a8", "f3g1", "a8b8", "g1f3"])
    source = rewrite_sample(tmp_path, "CCcc03", Moves=long_line)

    ids = {p["id"] for p in run(tmp_path / "out", source)}

    assert "CCcc03" not in ids


def test_selection_is_balanced_across_themes_and_buckets(tmp_path: Path) -> None:
    puzzles = run(tmp_path / "out", per_theme_and_bucket=1)

    per_group: dict[tuple[str, str], int] = {}
    for puzzle in puzzles:
        for theme in puzzle["themes"]:
            if theme in importer.THEME_ALLOWLIST:
                key = (theme, str(puzzle["bucket"]))
                per_group[key] = per_group.get(key, 0) + 1
    assert all(count <= 1 for count in per_group.values())


def test_a_second_import_of_the_same_source_is_byte_identical(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"

    importer.import_puzzles(SAMPLE, VERSION, first, 2)
    importer.import_puzzles(SAMPLE, VERSION, second, 2)

    for name in ("puzzles.jsonl", "puzzles.meta.json"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


def test_the_metadata_records_provenance_and_the_output_hash(tmp_path: Path) -> None:
    out = tmp_path / "out"
    puzzles = run(out)

    meta = json.loads((out / "puzzles.meta.json").read_text(encoding="utf-8"))

    assert meta["source_url"] == "https://database.lichess.org/lichess_db_puzzle.csv.zst"
    assert meta["source_version"] == VERSION
    assert meta["source_sha256"] == "sha256:" + hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
    assert meta["license"] == "CC0-1.0"
    assert meta["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert meta["theme_allowlist"] == list(importer.THEME_ALLOWLIST)
    assert meta["rating_buckets"] == {"low": [600, 1400], "medium": [1401, 1800], "high": [1801, 2400]}
    assert meta["puzzle_count"] == len(puzzles)
    assert meta["output_hash"] == "sha256:" + hashlib.sha256((out / "puzzles.jsonl").read_bytes()).hexdigest()


def test_a_source_version_that_is_not_a_snapshot_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(importer.PuzzleImportError, match="YYYY-MM snapshot"):
        importer.import_puzzles(SAMPLE, "july", tmp_path / "out")


def test_a_missing_source_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(importer.PuzzleImportError, match="missing source file"):
        importer.import_puzzles(tmp_path / "absent.csv", VERSION, tmp_path / "out")


def test_a_source_with_an_unexpected_header_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_text("PuzzleId,FEN,Moves\n", encoding="utf-8", newline="\n")

    with pytest.raises(importer.PuzzleImportError, match="unexpected header"):
        importer.import_puzzles(source, VERSION, tmp_path / "out")


def test_the_current_lichess_schema_with_daily_date_is_accepted(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    with SAMPLE.open(encoding="utf-8", newline="") as handle, source.open("w", encoding="utf-8", newline="") as output:
        reader = csv.reader(handle)
        writer = csv.writer(output)
        for index, row in enumerate(reader):
            writer.writerow([*row, "DailyDate" if index == 0 else "2026-12-01"])

    assert run(tmp_path / "out", source)


def test_a_source_without_a_single_usable_row_is_rejected(tmp_path: Path) -> None:
    source = rewrite_sample(tmp_path, "", Themes="endgame")
    rows = source.read_text(encoding="utf-8").splitlines()
    source.write_text("\n".join([rows[0]] + [row for row in rows[1:] if row.startswith("FFff06")]) + "\n")

    with pytest.raises(importer.PuzzleImportError, match="no usable puzzles"):
        importer.import_puzzles(source, VERSION, tmp_path / "out")


def test_the_shipped_catalogue_matches_the_recorded_hash_and_metadata() -> None:
    data = Path(importer.DEFAULT_OUTPUT_DIR)
    meta = json.loads((data / "puzzles.meta.json").read_text(encoding="utf-8"))
    jsonl = (data / "puzzles.jsonl").read_bytes()

    assert meta["output_hash"] == "sha256:" + hashlib.sha256(jsonl).hexdigest()
    assert meta["puzzle_count"] == len(jsonl.decode("utf-8").splitlines())


def test_every_shipped_puzzle_replays_legally_and_is_within_the_allowlist() -> None:
    data = Path(importer.DEFAULT_OUTPUT_DIR)
    meta = json.loads((data / "puzzles.meta.json").read_text(encoding="utf-8"))
    puzzles = [json.loads(line) for line in (data / "puzzles.jsonl").read_text(encoding="utf-8").splitlines()]

    assert puzzles, "the shipped catalogue must not be empty"
    for puzzle in puzzles:
        board = chess.Board(puzzle["fen"])
        for uci in puzzle["moves"]:
            board.push_uci(uci)
        assert len(puzzle["moves"]) % 2 == 0
        assert any(theme in importer.THEME_ALLOWLIST for theme in puzzle["themes"])
        low, high = meta["rating_buckets"][puzzle["bucket"]]
        assert low <= puzzle["rating"] <= high
        if "mateIn1" in puzzle["themes"] or "mateIn2" in puzzle["themes"]:
            assert board.is_checkmate()


def test_daily_import_uses_a_separate_file_and_deduplicates_the_position(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    lines = SAMPLE.read_text().splitlines()
    duplicate = lines[1].replace("AAaa01", "00best").replace("0 1,", "3 9,")
    source.write_text("\n".join([*lines, duplicate]) + "\n")
    output = tmp_path / "out"
    practice_source = tmp_path / "practice.csv"
    practice_source.write_text("\n".join([lines[0], *lines[2:]]) + "\n")
    run(output, practice_source)
    practice = (output / "puzzles.jsonl").read_bytes()
    path = importer.import_puzzles(source, VERSION, output, daily_count=1)
    assert path.name == "daily_puzzles.jsonl"
    assert json.loads(path.read_text())["id"] == "00best"
    assert (output / "puzzles.jsonl").read_bytes() == practice
    with pytest.raises(importer.PuzzleImportError, match="distinct"):
        importer.import_puzzles(source, VERSION, output, daily_count=2)


@pytest.mark.parametrize(
    "changes",
    [
        {"Popularity": "89"},
        {"NbPlays": "99"},
        {"PuzzleId": "12345678"},
        {"FEN": "6k1/5ppp/8/8/8/8/1PPP4/R5K1 b - - 0 1"},
    ],
)
def test_daily_import_excludes_unsuitable_mates(tmp_path: Path, changes: dict[str, str]) -> None:
    source = rewrite_sample(tmp_path, "AAaa01", **changes)
    with pytest.raises(importer.PuzzleImportError):
        importer.import_puzzles(source, VERSION, tmp_path / "out", daily_count=1)


def test_daily_catalogue_contains_a_thousand_distinct_short_mates() -> None:
    data = Path(importer.DEFAULT_OUTPUT_DIR)
    source = data / "daily_puzzles.jsonl"
    assert source.exists()
    meta = json.loads((data / "daily_puzzles.meta.json").read_text())
    assert meta["output_hash"] == "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest()
    assert meta["practice_sha256"] == "sha256:" + hashlib.sha256((data / "puzzles.jsonl").read_bytes()).hexdigest()
    ids = set()
    positions = set()
    for line in source.read_text().splitlines():
        row = json.loads(line)
        ids.add(row["id"])
        assert len(row["id"]) <= 7
        assert "mateIn1" in row["themes"]
        board = chess.Board(row["fen"])
        assert board.is_valid() and len(board.piece_map()) <= 8
        setup, answer = row["moves"]
        board.push_uci(setup)
        positions.add(board.board_fen())
        assert len(answer) == 4
        board.push_uci(answer)
        assert board.is_checkmate()
    assert len(ids) == len(positions) == meta["puzzle_count"] == 1000


def test_daily_selection_preserves_unaffected_slots_and_reserves_all_practice_themes(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    header, sample = SAMPLE.read_text().splitlines()[:2]
    rows = [sample.replace("AAaa01", "0001")]
    for i, file in enumerate("bcde", 1):
        rows.append(
            sample.replace("AAaa01", f"{i + 1:04d}")
            .replace("R5K1", f"{i}R{5 - i}K1")
            .replace("a1a8", f"{file}1{file}8")
        )
    source.write_text("\n".join([header, *reversed(rows)]) + "\n")
    path = importer.import_puzzles(source, VERSION, tmp_path, daily_count=5)
    puzzles = [json.loads(line) for line in path.read_text().splitlines()]
    practice = [
        dict(puzzles[0], id="other", themes=["fork"], fen=puzzles[0]["fen"].replace("0 1", "8 17")),
        dict(puzzles[0], id="0003"),
    ]
    (tmp_path / "puzzles.jsonl").write_text("".join(json.dumps(p) + "\n" for p in practice))
    path = importer.import_puzzles(source, VERSION, tmp_path, daily_count=3)
    assert [json.loads(line)["id"] for line in path.read_text().splitlines()] == ["0004", "0002", "0005"]
    with pytest.raises(importer.PuzzleImportError, match="distinct"):
        importer.import_puzzles(source, VERSION, tmp_path, daily_count=4)


def test_practice_and_daily_are_disjoint_by_id_and_solvable_position() -> None:
    def keys(filename: str) -> tuple[set[str], set[tuple[str, bool]]]:
        ids, positions = set(), set()
        for line in (importer.DEFAULT_OUTPUT_DIR / filename).read_text().splitlines():
            row = json.loads(line)
            board = chess.Board(row["fen"])
            board.push_uci(row["moves"][0])
            ids.add(row["id"])
            positions.add((board.board_fen(), board.turn))
        return ids, positions

    practice_ids, practice_positions = keys("puzzles.jsonl")
    daily_ids, daily_positions = keys("daily_puzzles.jsonl")
    assert not daily_ids & practice_ids
    assert not daily_positions & practice_positions
