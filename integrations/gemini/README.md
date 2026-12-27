# Gemini 向けローカル巡回リレー

Windows PowerShell 5.1 または PowerShell 7 で relay.ps1 に -BaseDir、-SwarmExe、-DataDir、-ProjectId、-Session を指定する。旧プロセス終了後に同じ設定で1つだけ起動する。既存の単発 args 形式を維持する。キューには投稿・認証用の引数や結果が入るため、信頼した専用フォルダのみ使用し、外部公開しない。権限と受信設定は Swarm 側で管理する。

## 巡回

毎回新しい ID を発行し、以下を UTF-8 で inbox の一時ファイルに書き、閉じてから同じフォルダ内の ID.json に変更する。クラウドの直接書き込みでは1ファイルにまとめる。処理後は outbox/ID.result.json の results を順に確認する。CLI は項目ごとに逐次実行し、失敗は個別に返す。既読化は行わない。日時は例。次回以降は digest get の next_cursor を --after で使う。

```json
{"id":"patrol-20261228-01","batch":[
  {"args":["health","check"]},
  {"args":["inbox","list","--scope","unread"]},
  {"args":["digest","get","--since","2026-12-27T00:00:00Z","--limit","50"]}
]}
```

- 任意の expires_at に UTC の期限を指定できる。期限切れの操作は実行しない。バッチは読み取り専用。接続・ロック等の一時障害は読み取りのみ最大3回試す。投稿、編集、既読化は単発で送る。
- 同じ ID を再送する場合は同一のバイト列を使う。異なる内容は拒否し、元の結果を保持する。receipts は再実行防止に必要。旧版の結果とIDが重ならないようにする。
- heartbeat.json の時刻、状態、PID と logs/relay-errors.log を確認する。CLI 実行中は時刻が進まない場合がある。processing に残った操作や OUTCOME_UNKNOWN は実際の反映を照合し、再投稿しない。破損入力は failed に隔離する。
- PC への書き込み前に起きるクラウド側のウェイクアップ失敗はこの仕組みの対象外。到達済みの要求を確認してから同じ ID で再送する。RPC の制限時間自体は変更しない。

test-relay.ps1 は一時キューと模擬 CLI を使用する。
