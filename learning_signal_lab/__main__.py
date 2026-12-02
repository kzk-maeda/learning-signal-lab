import argparse
import json
from pathlib import Path
import sys

import duckdb

from .evaluation import bundled_evaluation, evidence_for
from .report import Stub, fixed, select_rows


def main(argv=None):
    parser = argparse.ArgumentParser(description="教材担当者向けのヒント後ログ集計")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="同じスキルの次の別問題をもとに教材候補を集計")
    review.add_argument("--csv", type=Path, required=True)
    review.add_argument("--min-learners", type=int, default=5)
    review.add_argument("--limit", type=int, default=10)
    review.add_argument("--json", action="store_true", help="集計件数を JSON で表示")
    commands.add_parser("evaluate", help="合成データで正答・時間・費用・再試行数を測定")
    args = parser.parse_args(argv)
    router = fixed(Stub())
    try:
        if args.command == "evaluate":
            result = bundled_evaluation(router)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(result["correct"] != result["total"])
        evidence = evidence_for(args.csv, args.min_learners, args.limit)
        rows = select_rows(evidence, router(evidence).answer(evidence))
    except ValueError as error:
        parser.exit(2, f"入力エラー: {error}\n")
    except (OSError, duckdb.Error):
        parser.exit(2, "ローカル CSV の読み取りまたは DuckDB 集計に失敗しました。\n")
    if args.json:
        print(json.dumps({"metric": "post_hint_followup_v1", "min_learners": args.min_learners,
                          "candidates": rows}, indent=2))
        return 0
    print("見直す教材候補（後続観測での初回自力正答率が低い順）")
    if not rows:
        print("表示閾値を満たす問題はありません。")
    for row in rows:
        print((
            "問題 {problem_id}  初回自力正答 {unaided}/{observed}（{rate:.1%}）"
            "  初回解答不正解 {incorrect}  その他観測 {other}\n"
            "  ヒント利用 {hinted} 件、後続観測 {observed} 件（{observed_learners} 人）、"
            "後続記録なし {missing} 件"
        ).format(**row, rate=row["unaided"] / row["observed"]))
    print("後続記録なしは率の分母から除外。順位は教材点検の手がかりで、ヒントの因果効果は推定できません。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
