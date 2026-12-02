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

## モデルを選ぶ・確認する

`review` と `evaluate` は同じルートを使える。設定はコマンドごとに指定する。`models` は次の実行に使いたい引数を渡して設定を確認するためのコマンド。モデルや認証情報へのアクセスは発生しない。

| `--route` | 選択 |
|---|---|
| `stub`（既定） | ローカルの deterministic-stub。常にオフライン |
| `ergo` | Bedrock Converse の Global プロファイル `global.amazon.ergo-1.0` に固定 |
| `simple` | 抑制・limit 適用後の候補数が `--cutoff` 以下なら stub、超えたら Ergo（既定 4） |
| `switchyard` | 利用者が用意した NeMo Switchyard 搭載 LiteLLM ゲートウェイにモデルグループを指定 |

```sh
.venv/bin/python -m learning_signal_lab models --route ergo
.venv/bin/python -m learning_signal_lab review --csv fixtures/synthetic.csv --route simple --cutoff 4
.venv/bin/python -m learning_signal_lab evaluate --route stub
.venv/bin/python -m learning_signal_lab history --limit 5
```

`review --json` の `model_run` と `evaluate` の各問の `model_run` に、ルート、選択したバックエンド、要求したモデルまたはグループ（`requested_model`）、実行モデルの報告値（`reported_model`）、その出所（`model_source`）が入る。例えば stub は `deterministic-stub / local`。Switchyard はゲートウェイが返す `x-litellm-model-name` を記録する。ヘッダがない場合や値がグループ名の場合は未確認（null）。Bedrock Converse は要求したプロファイルを記録できるが、標準応答に実行モデルや処理先リージョンの明細がないので実行モデルは null。[Switchyard の応答ヘッダ](https://aws.amazon.com/blogs/machine-learning/route-coding-agent-requests-to-the-right-model-on-amazon-bedrock-with-nvidia-nemo-switchyard/)・[Converse の応答形式](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html)

### ローカルの実行履歴

分析用 DuckDB はインメモリ。モデル履歴は別ファイル `.private/model-runs.duckdb`（リポジトリ直下）に保存する。コマンドごとに `--db /local/path/runs.duckdb` で場所を選べる。別プロセスから同じ DB を指定して `history --json` を実行すれば、実行中の要求先と過去のモデルを確認できる。

`run_history_v1` テーブルにモデル呼び出しごとの UUID、UTC 開始時刻、コマンド・評価問 ID、モデル情報、状態、採点結果、応答時間、再試行数、費用を記録する。分析段階で入力エラーになったときはモデル履歴を作らない。モデルを呼ぶ直前に `running` を保存し、正常な応答は `ok`、呼び出し失敗・無効な回答は `error` に更新する。評価では応答が有効でも順位を誤れば `ok` かつ `passed=false` になる。強制終了で完了を確認できなかった行は `running` のまま残る。履歴の `latency_ms` はモデル呼び出し開始から結果検証まで、評価の応答時間には CSV 取り込みも含む。入力パス・個票・問題別の集計値・プロンプト・回答本文・鍵は履歴に保存しない。

### 任意の外部接続

外部モデルを呼ぶ実行には `--allow-live` が必要。外部に渡す入力は抑制を通過した教材 ID と 7 つの件数だけ。CLI は返された ID の過不足や重複を検証し、表示する数値はローカル集計から復元する。

- **Ergo** を使う場合は個人の AWS 環境で boto3 を追加する（`.venv/bin/python -m pip install boto3`）。`review` または `evaluate` に `--route ergo --region us-east-1 --allow-live` を指定する。Global の送信元リージョンは変更できる。非キャッシュ・再試行なしの Standard Global は 2026-12-02 確認の入力／出力 100 万トークンあたり 1／3 USD で推計する。[AWS モデルカード](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html)
- **Switchyard** は事前構成済みゲートウェイの HTTPS ベース URL を `--switchyard-url`、モデルグループを `--switchyard-group`（既定 `switchyard`）で指定し、`--route switchyard --allow-live` を加える。必要なら利用者が個人環境の `SWITCHYARD_API_KEY` を設定する。ゲートウェイは OpenAI 互換の `/v1/chat/completions` を提供する。ゲートウェイから実行モデル・費用・再試行数の根拠が得られない項目は null。単一の教材レビュー要求を送るため、ツール実行履歴を使う Stage 戦略の有効性は別途評価が必要。

オフライン検証には合成 fixture、偽の Bedrock クライアント、ループバックの模擬ゲートウェイを使う。実サービスへの認証・課金・デプロイはテストに含めない。
