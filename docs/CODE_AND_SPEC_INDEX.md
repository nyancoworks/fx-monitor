# コードと仕様の参照先

[判断と定時報告の現行仕様](MURPHY_PROFILE.md)を参照してください。以下は fx_system/ 内の担当箇所です。

| 役割 | コード |
| --- | --- |
| 定時実行・取得・予算 | private_runtime.py、main.py、daily_credit.py |
| 確定足・品質 | data_quality.py、indicator_inputs.py、indicator_refresh.py |
| 主軸・仕掛け・価格計画・選定 | murphy_profile.py、span_special.py |
| 失効・再仕掛け | scenario_guard.py |
| 保存・前回比較 | strategy_report_export.py、scenario_continuity.py |
| 定時本文・配信束 | murphy_report.py、delivery_bundle.py |
| NY17 | ny17_storage/transport.py、ny_archive_status.py |

旧仕様書は履歴参照用です。保存済み本文は記録時の版で復元し、原本を保全します。

## NY17の保存と復旧

通常収集と手動の履歴確認は、非公開データリポジトリの
`ny17-validation-collection` にある `generation.json` とペア別・期間別の圧縮オブジェクトを使う。
確認対象は公開コミット、保持した3世代のルート、区分ごとの容量、参照オブジェクトのSHA。
読取り不能やハッシュ不一致があれば公開を止め、確認済みの公開コミットと保全した価格原本から復元する。
区分の使用量が192 MiBに達したら次区分を準備し、1区分の上限を256 MiBとする。
受領済みの差分や訂正は検証済みの世代を基点に取り込み、公開済みの参照を強制更新しない。
