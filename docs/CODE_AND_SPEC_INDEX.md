# コードと仕様の参照先

現在の32評価と定時報告には[マーフィー流判断と定時表示](MURPHY_PROFILE.md)を使用する。実装・本番反映・自然実行の状態は[管理Issue #1](https://github.com/nyancoworks/fx-monitor/issues/1)で管理する。

| 役割 | コード・文書 |
| --- | --- |
| 取得・確定足品質・指標準備 | `main.py`、`data_quality.py`、`indicator_inputs.py`、`indicator_history.py`、`indicator_refresh.py` |
| 現行指標・価格計画・32評価 | `murphy_profile.py`、`span_special.py`、`standard_technicals.py`、`scheduled_outlook.py` |
| 定時TOP3・カード表示 | `murphy_report.py`、`task_report.py`、`MURPHY_PROFILE.md` |
| 保存・完全復元・履歴・前回条件 | `strategy_report_export.py`、`saved_standard_inputs.py`、`scenario_continuity.py`、`scenario_followthrough.py`、`diagnostics/monitoring_result_history.py`、`PRIVATE_REPORT_READING.md` |
| 保存通貨強弱・経済指標・政策資料 | `strategy_strength.py`、`economic_calendar_context.py`、`ECONOMIC_CALENDAR.md`、`POLICY_REFERENCE.md` |
| NY17確定足・保存と復元 | `ny17_storage/transport.py`、`ny_archive_status.py`、`ARCHIVE_INVENTORY.md` |

パスは特記がなければコードが`fx_system/`、文書が`docs/`内。既存workflow・保管CLIなどはPython import以外からも呼ばれるため、importがないだけで削除しない。

旧版のDMA・ディナポリMACD・Preferred Stochastic・スパンモデル・PA・レンジ解釈と、その計算器/テストは当時の保存判断・元本文の復元に必要な範囲で保持する。旧版仕様には先頭に区別を表示する。保存データの旧フィールド名を読む処理は、不要になった生成器とは区別する。

参照・復元用途のない旧PA/RCI shadow、旧H4セットアップと近傍目標提案、H1/H4比較、参考ゾーン、観測H1からの旧マクロ参考生成、旧screeningラッパーと入力層診断、未使用のEMA10/20/30等の一括診断は撤去した。履歴原本・非公開証跡は削除しない。

現在の評価には `span_special.py` のスパン観測を使う。旧スパン解釈と計算の経緯は[過去のスパンモデル資料](SPAN_MODEL_SPECIAL.md)を参照。


## NY17の保存と復旧

通常収集と手動の履歴確認は、非公開データリポジトリの
`ny17-validation-collection` にある `generation.json` とペア別・期間別の圧縮オブジェクトを使う。
確認対象は公開コミット、保持した3世代のルート、区分ごとの容量、参照オブジェクトのSHA。
読取り不能やハッシュ不一致があれば公開を止め、確認済みの公開コミットと保全した価格原本から復元する。
区分の使用量が192 MiBに達したら次区分を準備し、1区分の上限を256 MiBとする。
受領済みの差分や訂正は検証済みの世代を基点に取り込み、公開済みの参照を強制更新しない。
