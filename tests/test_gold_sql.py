import json
import unittest
from pathlib import Path

import duckdb

from learning_signal_lab.analysis import _load_csv, analyze
from learning_signal_lab.evaluation import _input_subset


ROOT = Path(__file__).resolve().parents[1]


class GoldSQLTest(unittest.TestCase):
    def test_reference_and_runtime_match_each_hand_scored_case(self):
        cases = json.loads((ROOT / "eval" / "cases.json").read_text(encoding="utf-8"))
        reference_sql = (ROOT / "eval" / "reference.sql").read_text(encoding="utf-8")
        fixture = ROOT / "fixtures" / "synthetic.csv"
        self.assertTrue(cases)

        for case in cases:
            with self.subTest(case=case["id"]), _input_subset(fixture, case.get("orders")) as path:
                parameters = [case["min_learners"], case["limit"]]
                with duckdb.connect(":memory:", config={"threads": "2"}) as connection:
                    _load_csv(connection, path)
                    cursor = connection.execute(reference_sql, parameters)
                    columns = [column[0] for column in cursor.description]
                    reference = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

                self.assertEqual(reference, case["expected"], "reference SQL versus hand score")
                self.assertEqual(analyze(path, *parameters), reference, "runtime versus reference SQL")
