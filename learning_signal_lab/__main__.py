import argparse
import json
from pathlib import Path
import sys

import duckdb

from .evaluation import bundled_evaluation, evidence_for
from .history import recent_runs
from .observation import ModelObserver
from .report import BedrockErgo, Stub, select_rows
from .routing import RoutingError, Switchyard, make_selector


DEFAULT_DB = Path(__file__).resolve().parents[1] / ".private" / "model-runs.duckdb"


def add_routing(parser):
    parser.add_argument("--route", choices=("stub", "ergo", "simple", "switchyard"), default="stub")
    parser.add_argument("--cutoff", type=int, default=4, help="simple が stub を使う最大候補数")
    parser.add_argument("--region", default="us-east-1", help="Bedrock を呼び出す AWS リージョン")
    parser.add_argument("--switchyard-url", help="自分で用意した LiteLLM のベース URL")
    parser.add_argument("--switchyard-group", default="switchyard", help="ゲートウェイのモデルグループ")
    parser.add_argument("--allow-live", action="store_true", help="選択した外部モデルの呼び出しを許可")


def add_db(parser):
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="実行履歴のローカル DuckDB")


def show_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def settings(args):
    targets = {
        "stub": [Stub.model_id], "ergo": [BedrockErgo.model_id],
        "simple": [Stub.model_id, BedrockErgo.model_id], "switchyard": [args.switchyard_group],
    }
    config = {"route": args.route, "configured_targets": targets[args.route],
              "live_enabled": args.allow_live, "history_db": str(args.db)}
    if args.route in ("ergo", "simple"):
        config["bedrock_region"] = args.region
    if args.route == "simple":
        config["stub_max_candidates"] = args.cutoff
    if args.route == "switchyard":
        if args.switchyard_url:
            Switchyard(args.switchyard_url, args.switchyard_group)
        config["gateway_configured"] = bool(args.switchyard_url)
    return config


def model_line(run):
    return (f"{run['route']} → {run['backend']} / 指定 {run['requested_model']} / "
            f"実行モデル {run['reported_model'] or '未確認'}"
            + (f"（{run['model_source']}）" if run["model_source"] else ""))


def main(argv=None):
    parser = argparse.ArgumentParser(description="教材担当者向けのヒント後ログ集計")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="同じスキルの次の別問題をもとに教材候補を集計")
    review.add_argument("--csv", type=Path, required=True)
    review.add_argument("--min-learners", type=int, default=5)
    review.add_argument("--limit", type=int, default=10)
    review.add_argument("--json", action="store_true", help="集計と実行モデルを JSON で表示")
    evaluate = commands.add_parser("evaluate", help="合成データで正答・時間・費用・モデルを測定")
    models = commands.add_parser("models", help="指定した設定と候補モデルを呼び出し前に確認")
    history = commands.add_parser("history", help="実行中・過去のモデル履歴を新しい順に閲覧")
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--json", action="store_true")
    for sub in (review, evaluate, models):
        add_routing(sub)
        add_db(sub)
    add_db(history)
    args = parser.parse_args(argv)

    try:
        if args.command == "history":
            runs = recent_runs(args.db, args.limit)
            if args.json:
                show_json(runs)
            else:
                for run in runs:
                    label = run["command"] + ("/" + run["case_id"] if run["case_id"] else "")
                    print(f"{run['started_at']} {label} {run['status']}  {model_line(run)}")
                if not runs:
                    print("実行履歴はありません。")
            return 0
        if not 0 <= args.cutoff <= 100:
            parser.error("--cutoff は 0～100 の整数です。")
        if args.command == "models":
            show_json(settings(args))
            return 0
        if args.route in ("switchyard", "ergo") and not args.allow_live:
            parser.error("外部モデルの呼び出しには --allow-live が必要です。設定の確認には models を使えます。")
        selector = make_selector(args.route, cutoff=args.cutoff, region=args.region,
                                 switchyard_url=args.switchyard_url, switchyard_group=args.switchyard_group,
                                 allow_live=args.allow_live)
        observer = ModelObserver(args.db, args.route, args.command, selector)
        if args.command == "evaluate":
            result = bundled_evaluation(selector, observer=observer)
            show_json(result)
            return int(result["correct"] != result["total"])
        evidence = evidence_for(args.csv, args.min_learners, args.limit)
        try:
            rows = select_rows(evidence, observer.invoke(evidence))
        except Exception:
            observer.finish("error")
            raise
        run = observer.finish("ok")
    except (ValueError, RoutingError) as error:
        parser.exit(2, f"実行エラー: {error}\n")
    except (OSError, duckdb.Error):
        parser.exit(2, "ローカル CSV または DuckDB の読み書きに失敗しました。\n")
    if args.json:
        show_json({"metric": "post_hint_followup_v1", "min_learners": args.min_learners,
                   "candidates": rows, "model_run": run})
        return 0
    print(model_line(run))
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
