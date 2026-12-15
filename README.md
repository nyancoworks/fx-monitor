# FX Monitor

16通貨ペア × スイング/デイトレードの裁量判断支援プログラムです。自動発注・ポジション管理は行いません。

## 現行仕様

[判断と定時報告の仕様](docs/MURPHY_PROFILE.md)に、16ペア×2戦略の判断手順と利用者が確認する範囲をまとめています。[実装とNY17復旧手順](docs/CODE_AND_SPEC_INDEX.md)から担当コードを確認できます。Issueは変更履歴・運用記録として扱います。

コード・Actionsは公開、価格原本・キャッシュ・保存評価・履歴は非公開です。定時報告では対象枠の保存済み本文を使用します。処理の成功だけでは端末への通知到達を確認できません。

## オフライン確認

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -q
```

このリポジトリには合成データによる移行・判断・保存等の回帰テストを掲載しています。元製品の全回帰テストと実データfixtureは、非公開側で保持・検証しています。テストコマンドは市場データを取得しません。

## 非公開状態を使う実行

`FX_DATA_ROOT`に非公開データcheckoutの絶対パスを指定すると、保存入力・出力・原本の参照先を変更できます。未指定時は旧checkoutのレイアウトを維持します。

公開Actionsは`fx_system.private_runtime`から固定された処理を起動します。子プロセスの価格を含む出力とエラーは公開ログへ流さず、非公開checkout内の一時診断へ保存し、設定済みキー/トークン値を伏せます。これら一時診断はrunner終了後の永続保管を保証しません。保存評価の原本は非公開snapshot/履歴です。

収集workflowは`workflow_dispatch`のみで、所有者が`FX_COLLECTION_ENABLED=true`を設定するまでjobは実行されません。さらに非公開側の`migration/READY.json`で原本byte照合・完全NY17復元・正規32検証を確認するまで市場API呼出しへ進みません。非公開側の移行判定と自然運用受入は完了しています。これらの既存ゲートは維持し、確認目的の手動実行や収集頻度の増加は行いません。

運用で使用する所有者設定は`TWELVE_DATA_API_KEY`と、対象非公開データrepoだけにContents read/writeを付けた`FX_DATA_REPO_TOKEN`です。値をIssue・チャット・ログへ貼らないでください。既存時刻の起動先を置換する際は旧収集と二重実行しません。

直接`python -m fx_system.main`を実行すると市場API取得と詳細出力を伴います。移行確認や公開workflowの呼出しには使わず、上記の実行経路を使用してください。
