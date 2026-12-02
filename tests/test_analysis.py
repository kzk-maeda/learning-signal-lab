import csv
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from learning_signal_lab.analysis import analyze


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic.csv"
COLUMNS = (
    "order_id", "user_id", "problem_id", "skill_id", "hint_count", "correct",
    "first_action", "original", "answer_type",
)
OUTPUT_COLUMNS = (
    "problem_id", "hinted", "observed", "missing", "unaided", "incorrect", "other",
    "observed_learners",
)


class AnalyzeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.csv_path = Path(directory.name) / "events.csv"

    def write_csv(self, rows, columns=COLUMNS):
        with self.csv_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows(rows)
        return self.csv_path

    def test_ranks_fixture_and_reconciles_counts(self):
        rows = analyze(FIXTURE)

        self.assertEqual(
            [tuple(row[column] for column in OUTPUT_COLUMNS) for row in rows],
            [
                (300, 9, 9, 0, 3, 6, 0, 9),
                (20, 6, 6, 0, 2, 4, 0, 6),
                (100, 8, 6, 2, 2, 2, 2, 5),
                (400, 5, 5, 0, 4, 1, 0, 5),
            ],
        )
        for row in rows:
            self.assertEqual(set(row), set(OUTPUT_COLUMNS))
            self.assertTrue(all(type(value) is int for value in row.values()))
            self.assertEqual(row["hinted"], row["observed"] + row["missing"])
            self.assertEqual(row["observed"], row["unaided"] + row["incorrect"] + row["other"])

    def test_uses_numeric_log_order_even_when_csv_order_changes(self):
        with FIXTURE.open(newline="", encoding="utf-8") as stream:
            header, *rows = list(csv.reader(stream))

        self.assertEqual(analyze(self.write_csv(reversed(rows), header)), analyze(FIXTURE))

    def test_chooses_first_distinct_shared_skill_event_per_learner(self):
        rows = []
        for user_id in range(1, 6):
            origin = (8, user_id, 10, 11, 2, 0, 1, 1, "choose_1")
            rows.extend([
                # The input rows are in reverse chronological order for each learner.
                (13, user_id, 30, "11_12", 0, 0, 0, 1, "choose_1"),
                (12, user_id, 10, 11, 1, 0, 1, 1, "choose_1"),
                (11, user_id, 20, 12, 0, 1, 0, 1, "choose_1"),
                (10, user_id, 10, 11, 0, 0, 0, 1, "choose_1"),
                (9, user_id, 90, 91, 0, 0, 0, 1, "choose_1"),
                origin,
                origin,
                (8, user_id, 10, 12, 2, 0, 1, 1, "choose_1"),
                (7, user_id, 21, 11, 0, 0, 0, 1, "choose_1"),
            ])

        self.assertEqual(
            analyze(self.write_csv(rows)),
            [dict(zip(OUTPUT_COLUMNS, (10, 10, 10, 0, 5, 5, 0, 5)))],
        )

    def test_requires_an_unaided_first_answer_and_keeps_incorrect_separate(self):
        outcomes = [(0, 1, 0), (1, 0, 0), (1, 0, 1), (1, 1, 0), (0, 0, 2), (0, 0, "")]
        rows = []
        for user_id, (hint_count, correct, action) in enumerate(outcomes, start=1):
            rows.extend([
                (10, user_id, 100, 1, 1, 0, 1, 1, "choose_1"),
                (20, user_id, 200, 1, hint_count, correct, action, 1, "choose_1"),
            ])

        self.assertEqual(
            analyze(self.write_csv(rows)),
            [dict(zip(OUTPUT_COLUMNS, (100, 6, 6, 0, 1, 1, 4, 6)))],
        )

    def test_suppression_uses_observed_distinct_learners_before_limit(self):
        result = analyze(FIXTURE, min_learners=6, limit=3)

        self.assertEqual([row["problem_id"] for row in result], [300, 20])
        self.assertEqual(analyze(FIXTURE, min_learners=10), [])
        self.assertEqual([row["problem_id"] for row in analyze(FIXTURE, limit=1)], [300])

    def test_rejects_invalid_tool_arguments(self):
        for arguments in (
            {"min_learners": 4}, {"min_learners": 1_000_001}, {"min_learners": 5.0},
            {"limit": 0}, {"limit": 101}, {"limit": True}, {"limit": "1"},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                analyze(FIXTURE, **arguments)

    def test_rejects_conflicting_duplicate_events(self):
        origin = (10, 1, 100, 1, 1, 0, 1, 1, "choose_1")
        for conflict in (
            (10, 1, 101, 2, 1, 0, 1, 1, "choose_1"),
            (10, 1, 100, 2, 1, 1, 1, 1, "choose_1"),
        ):
            with self.subTest(conflict=conflict), self.assertRaises(ValueError):
                analyze(self.write_csv([origin, conflict]))

    def test_ignores_extra_columns_and_keeps_raw_values_out_of_errors(self):
        with FIXTURE.open(newline="", encoding="utf-8") as stream:
            header, *rows = list(csv.reader(stream))
        private_marker = uuid4().hex
        decorated = [[*row, private_marker] for row in rows]
        self.assertEqual(analyze(self.write_csv(decorated, [*header, "answer_text"])), analyze(FIXTURE))

        with self.assertRaises(ValueError) as error:
            analyze(self.write_csv([(private_marker, 1, 100, 1, 0, 1, 0, 1, "choose_1")]))
        self.assertNotIn(private_marker, str(error.exception))

    def test_rejects_missing_header_and_accepts_header_only(self):
        with self.assertRaises(ValueError):
            analyze(self.write_csv([], [column for column in COLUMNS if column != "order_id"]))

        self.assertEqual(analyze(self.write_csv([])), [])


if __name__ == "__main__":
    unittest.main()
