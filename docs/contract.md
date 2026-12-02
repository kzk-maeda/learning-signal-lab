# 教材レビューの集計契約 v1

担当者がヒントや例題を点検する順番を決めるための記述統計。個々の生徒への回答・評価には使わない。会社のデータ・アカウントは対象外。著者が作った合成 CSV のみをリポジトリに含める。

## データと順序

対象は修正版 skill_builder_data_corrected_collapsed.csv。公開元は利用無料と記載し、論文には Skill-builder 個別ページの URL と Feng, Heffernan & Koedinger (2009), *Addressing the assessment challenge in an Intelligent Tutoring System that tutors as it assesses*, UMUAI 19, 243–266 の引用を求める。再配布ライセンスの指定は確認できないため、CSV は各利用者が配布元から取得しリポジトリ外に置く。公開元の CSV ヘッダを確認済み。最初の無名の列は行番号で、学習順序には使用しない。[データ説明](https://sites.google.com/site/assistmentsdata/home/2009-2010-assistment-data)／[修正版・引用案内](https://sites.google.com/site/assistmentsdata/home/2009-2010-assistment-data/skill-builder-data-2009-2010)／[詳細な列定義](https://sites.google.com/site/assistmentsdata/an-explanation-on-how-to-interpret-our-data-sets)

- user_id はローカルで同一学習者を照合するキー。order_id は元ログの時系列 ID。整数で比較し、CSV 行順・opportunity・問題 ID を時間の代理にはしない。
- problem_id は教材の問題キー。original=1 の本問かつ answer_type が open_response 以外の採点可能な問題を対象にする。自由記述式で常に正答と記録される open_response は除く。answer_text や所属情報は解析に取り込まない。
- skill_id は修正版の整数 ID またはアンダースコア区切りの集合。欠損スキルのイベントは比較不能なので除く。同じ学習者・同じ order_id の同一記録や複数スキルの行はスキルの和集合で一度にまとめる。問題・採点等が矛盾する重複はエラー。
- hint_count は当該問題で使ったヒント数。年次ページの旧表にある説明は詳細な列定義で補った。correct は初回正答フラグ。0 には支援要求も含む。first_action は 0 が解答、1 がヒント、2 が足場掛け、空欄は操作なし。操作の全時系列や学習者の意図は復元できない。

## 集計単位と出力

1. 対象本問の hint_count > 0 を起点とする。同じ問題でも別の order_id のヒント利用は新たな学習機会として数える。
2. 同一学習者で order_id がより大きく、同じスキルを一つ以上持つ別の problem_id のうち、最初の対象本問を選ぶ。同じ問題の再出現・別スキルは読み飛ばす。起点ごとに後続は最大一件。共有スキルの個数や入力の重複で分子・分母は増えない。
3. 後続があれば「初回自力正答」(correct=1, first_action=0, hint_count=0)、「初回解答不正解」(correct=0, first_action=0)、「その他観測」(支援開始・操作なし等) を区別。後続なしは「記録なし」。H=ヒント利用起点数、O=後続観測数、U=初回自力正答数。H=O+記録なし、O=U+初回解答不正解+その他観測。
4. 問題別に U/O の昇順、同率なら O の降順、さらに数値 problem_id の昇順。O=0 の率は未定義。後続観測のある異なる学習者数が既定で 5 人以上の問題だけ表示する。閾値を引き上げることはできる。閾値はグループ単位で、個々の内訳セルに匿名性を保証するものではない。
5. 問題別集計だけをモデル境界に渡す。出力には分子・分母と未観測数を併記する。習熟で出題が終了する設計や観察期間の終端も未観測を生む。未観測を不正解・離脱に含めず、順位からヒントの因果効果を推定しない。

## 入力版の照合

2026-12-02 に修正版リンクから取得した CSV はヘッダを除き 346,860 行、64,412,812 バイト。SHA-256 は `162ef8d2d28bcbfea6591a282994062bd8d5eaa00636544292a0d268dca6e5da`。この版の全行で review CLI を実行した。利用者が用意する CSV はヘッダと値域で検証し、合成・抽出入力も受け付ける。
