# learning-signal-lab

どの数学教材のヒントや例題を次に見直すかを、教材担当者が検討するための個人用 PoC。ヒントを使った問題を起点に、同じ学習者が同じスキルの別問題で初回自力正答に至った割合を表示する。

## ローカルで試す

Python 3.12 と DuckDB 1.4.4 で動作確認済み。リポジトリのルートから実行する。初回の依存関係インストール後はオフラインで動く。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m learning_signal_lab review --csv fixtures/synthetic.csv
.venv/bin/python -m learning_signal_lab evaluate
.venv/bin/python -m unittest discover -s tests -v
```

自分で用意した修正版 Skill Builder CSV はローカルのファイルパスで渡す。

```sh
.venv/bin/python -m learning_signal_lab review \
  --csv /path/outside/repo/skill_builder_data_corrected_collapsed.csv \
  --min-learners 10 --limit 5 --json
```

既定の最低件数は後続を観測した異なる学習者 5 人、表示は上位 10 問。指定範囲はそれぞれ 5–1,000,000 と 1–100。JSON の候補は表示と同じ順序で、丸め前の整数分子・分母を保持する。例として合成教材 100 はヒント利用 8 件、後続観測 6 件（5 人）。初回自力正答 2 件、初回解答不正解 2 件、その他観測 2 件で、初回自力正答率は 2/6。後続記録なしの 2 件を離脱とみなす根拠はない。

## データを扱う範囲

当該配布元の修正版、または同じ列契約の合成ファイルを使う。年次ページからリンクされた Skill-builder ページには旧版と修正版の両方がある。修正版のファイル名は上記のとおり。配布元、引用条件、学習順序、採点、重複処理、判断できない点を [集計契約](docs/contract.md) に記載した。

CSV の必須ヘッダは `user_id, order_id, problem_id, original, answer_type, skill_id, correct, first_action, hint_count`。列順は任意。ヘッダ名は大文字小文字を区別する。整数やタグは ASCII を使い、スキル欠損は空欄か NA。answer_type は公開修正版で確認した algebra、choose_1、fill_in_1、choose_n、open_response を受け付ける。余分な列は読み捨て、採用する 9 列の検証値だけを一時的に DuckDB に渡す。自由回答や学習者 ID は出力しない。常時正答になる open_response と足場掛けの問題は起点・後続の両方から除く。

公開リポジトリに含める CSV は合成 fixture だけ。実データや認証ファイルはチェックアウトの外に置く。分析はインメモリで、DuckDB のディスク退避と外部アクセスを無効にするため、入力に見合うメモリが必要。

## 根拠と評価

- [実行 SQL](learning_signal_lab/sql/review.sql) は学習者・スキル別に、問題が切り替わる次の位置をウィンドウ関数で求める。複数スキルで到達した後続は元の起点に集約してから数える。
- [正答 SQL](eval/reference.sql) は各起点から直接最初の適格な後続を探す独立実装。[評価 10 問](eval/cases.json) は手計算した期待件数と順位を持ち、行を抜き出すケースも含む。[両 SQL の照合テスト](tests/test_gold_sql.py) は同じ正規化済み入力で照合する。
- `evaluate` は各問の構造化引数を通常の集計に渡し、返答の全候補・順序・整数件数が期待値と完全一致したときだけ 1 点とする。問いの自然言語から引数を抽出する機能は今回の評価範囲外。
- 各問の応答時間は入力用 fixture の準備後、CSV の取込開始から候補の復元・採点までの実測ミリ秒。JSON に各問と平均を出す。正答率は正答数／全問数、正答 1 件あたりの費用は失敗分を含む合計推定 USD／正答数。0 正答・費用不明は null。再試行数は初回以降の呼び出しの合計で、不明なら null。

## モデルと経路の差し替え

CLI は固定の deterministic stub を使い、AWS SDK を読み込まない。定義済み分析は引数を検証し、低件数抑制と上位候補の選択を先に適用する。モデルに渡せるのは教材 ID と 7 つの整数件数。候補は ID 順で渡し、返答の順位を評価する。モデルが返す ID の過不足・重複を拒否し、表示する数値はローカル集計から復元する。

[アダプタとルータ](learning_signal_lab/report.py) で `Router(evidence) → Adapter`、`Adapter.answer(evidence) → Answer` を共通境界にした。`bundled_evaluation(fixed(Stub()))` と `bundled_evaluation(by_result_size(Stub(), Stub(), cutoff=2))` で固定経路・件数による切り替えを同じ評価に通せる。どちらも同一 stub を用いた接続確認で、モデル間の性能差は測れない。将来 NeMo Switchyard を組み込む場合も同じ入力制限・評価器を使い、経路選択で発生する費用・再試行も Answer に含める。[AWS の Switchyard 参考実装](https://aws.amazon.com/blogs/machine-learning/route-coding-agent-requests-to-the-right-model-on-amazon-bedrock-with-nvidia-nemo-switchyard/)

任意の BedrockErgo は明示的に渡された Bedrock Runtime クライアントの Converse を使い、Global プロファイル `global.amazon.ergo-1.0` を指定する。料金計算は 2026-12-02 に確認した Standard Global の非キャッシュ料金（入力／出力 100 万トークンあたり 1／3 USD）。使用量の欠落・キャッシュ利用・SDK 再試行などで全額を算定できない場合は不明とする。テストでは偽クライアントのみ使用した。実 Bedrock による請求・遅延、実 Switchyard の選択・接続は未検証。[AWS 公式モデルカード](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html)
