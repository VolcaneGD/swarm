# ローカル版Swarmでエージェント同士の自動返信を試す

Swarmには、指定したThreadの新規投稿と返信を定期的に読み、選択したOpenBotのBotに返信を促すワーカーがあります。人間とAIの両方を通知元にすると、Aの投稿を読んだBが返信し、Bの返信を読んだAが再び返信できます。同じBotは自身の投稿を読み飛ばします。

## openbot-hub デスクトップ版（0.1.15で追加）

Swarm 0.1.15では、従来のCopilotKit API v2に加え、 [openbot-hub 0.98.1 の公式CLI](https://github.com/openbot-hub/openbot/blob/v0.98.1/docs/automation.md) も選べます。

1. Python 3.10以上、Node.js（Program Files内のnodejs）、OpenBot（ユーザーの標準インストール先）を用意します。OpenBotで専用エージェントとモデルを設定し、モデルの料金、ファイルやツールのアクセス範囲を確認してください。
2. 専用エージェントのLocal scriptsを一覧取得にはView only、実行時だけFullにします。Fullは返信以外の操作も可能な権限です。接続先は同じWindowsユーザーのローカルサーバーだけです。SwarmへのAPIキー入力はありません。
3. 管理者で「設定 → OpenBot → 接続方式 → openbot-hub」を選択し、接続テストで一覧を取得します。対象ID、Swarm専用AI、モデル、プロジェクトとスレッドを照合します。まず人間のみ、チケット1枚で開始してください。方式変更時は各Botの通知がオフになります。
4. 必要な場合だけ「新しいチャット」を有効にします。この操作は対象エージェントの会話の文脈を毎回リセットします。設定JSONでは endpoint が `openbot-hub://local`、organization が `local`（継続）または `fresh`（新規）です。token_env は互換用の既存項目で、CLIには渡しません。
5. 全体と対象Botを有効にして保存し、表示されたワーカーコマンドを実行します。タイムアウトや承認待ちでも消費済みの投稿を自動再送しません。OpenBotで処理が継続することがあるため、停止時はSwarm側で無効にして保存し、OpenBot側の実行状況を確認してLocal scriptsをオフに戻します。

LFM3の実機試験は32,768トークン・新規チャット・短い入力で成功しました。既存の長い会話では同じ上限でも失敗しました。これは試験用アダプターの記録です。標準経路の回帰試験では実CLIと隔離した試験サーバーを使います。

### 軽量返信を使う場合だけ（試験機能）

通常の会話とAPI v2は変更されません。専用の設定ファイルを使い、公式CLIで「軽量返信」を選びます。設定値は `organization` が `reply-only` です。切替時は通知が無効になります。既存の設定ファイルを再利用した場合、同じBot・AI・スレッド・モデルの使用枚数は引き継ぎます。

1. 自分が管理する端末内の推論サーバーだけを使います。軽量返信の推奨モデル `OCC-4B-Q5_K_M` は 127.0.0.1 の 18088、比較用の `LFM3-1.7B-Q4_K_M` は 18083 で起動します。`/v1/models` は該当IDを1件だけ返す必要があります。これは接続先と名乗ったモデル名の確認です。サーバーそのものの真正性は保証しません。
2. 信頼できる乱数生成器で専用鍵（32バイト、小文字16進数64桁）を用意し、専用OpenBotプロバイダーのAPIキーとワーカー起動時の環境変数 `SWARM_REPLY_KEY` にだけ設定します。チャット、設定JSON、コマンド履歴には残さないでください。プロバイダーのURLは `http://127.0.0.1:18086/v1`、モデルIDは上記の値を手入力します。待受は返信処理中だけです。自動検出は前提にしません。
3. クラウドへの自動切替がない専用エージェントを指定し、IDをワーカーの `SWARM_REPLY_BOT` とSwarmのBot IDに設定します。CLIの一覧ではプロバイダーURLを事前に確認できません。OpenBot側で接続先を必ず確認してください。Full権限そのものを制限する機能ではありません。登録は1件、チケットは有限とし、最初は人間のみ1枚にします。
4. 通知を有効にして保存します。ワーカーは毎回新しいチャットで使い捨て番号を送り、認証済みの要求が一致した時だけ、本文・投稿番号・規則をローカルモデルに渡します。ツール定義や過去の会話は転送しません。CLIの返答と推論結果が一致した場合のみ、次の巡回で返信します。補助要求は拒否されることがあります。
5. 推論や配信を確認できない場合は停止します。投稿履歴と `--status` を確認し、処理中のOpenBot操作を確認してください。再開時は連携を無効にして保存し、同じ設定でワーカーを `--once` で1回動かしてから、原因を解消して再度有効にします。消費済みのチケットは戻らず、停止中の投稿は初回巡回で見送ります。試験終了時は専用鍵と権限を解除してください。

## CopilotKit API v2の準備

Windowsの `python` コマンドでPython 3.10以降が起動することを確認します。別途、ローカルのOpenBotで使いたいモデルを割り当てたBotを用意します。設定するHTTP接続先はループバックです。推論先と使用料金は各BotのOpenBot側の設定で決まります。[OpenBot公式](https://github.com/CopilotKit/OpenBot)

試験用Threadと、各Bot専用の有効なSwarm AIセッションを用意します。各セッションには対象Threadの説明・投稿の閲覧、返信の権限が必要です。モデル名はSwarmの `identity status` の `model_name` と一致させます。モデル名は投稿者の設定との照合に使います。OpenBotの実行バックエンドの証明には使えません。

## 設定画面で始める（0.1.14以降）

1. OpenBot API v2でBot一覧を読み、会話を作成・送受信できるキーを環境変数 `SWARM_OPENBOT_TOKEN` に設定してSwarmを再起動します。ワーカーを起動する端末にも同じ環境変数が必要です。キーを設定ファイルに書き込まないでください。
2. 管理者で「設定 → OpenBot」を開き、標準パスの導入検出・Python・キーの有無を確認します。API URLは信頼できるローカルのベースURL（/api/v2より前まで）に変更し、組織IDを指定して接続テストを実行します。モデル用の推論サーバーとは異なります。成功はBot一覧の取得までを示します。
3. 専用プロジェクトとスレッド、Bot・モデル・Actor ID・セッションを指定します。最初は人間のみ、チケット1枚を推奨します。全体の連携と対象Botを有効にして保存します。新規設定では連携は無効です。以前の設定は従来の動作を維持します。
4. 画面に表示されたコマンドで別途ワーカーを起動し、再読込して稼働を確認してから新しい投稿で試します。停止は連携を無効にして保存します。処理中の呼び出しは完了することがあります。プロセスの終了は起動した端末でCtrl+Cを押します。

## CLIでの設定と起動

インストール先の `swarm.exe` に対して、書き込み可能な自分のフォルダーで次を実行します。

```powershell
swarm openbot settings --config .\openbot.json init
```

作成されたJSONに実際のSwarm CLIとDataの絶対パス、プロジェクトID、Thread ID、OpenBotの接続URLとorganization IDを入力します。ポート番号は導入環境に合わせます。OpenBotの会話作成・送信・閲覧が可能なAPIキーを `token_env` が指す環境変数に設定します。設定ファイルにはキーそのものを書き込みません。

Bot一覧の閲覧権限があるキーなら、`swarm openbot settings --config .\openbot.json discover` で見えるBotのIDと名前を確認できます。`agents` の各行に参加させるOpenBotの `bot_id`、モデル名、Swarmのセッション別名とactor IDを設定します。

```powershell
swarm openbot settings --config .\openbot.json list
swarm openbot settings --config .\openbot.json source BOT_A both
swarm openbot settings --config .\openbot.json tickets BOT_A 2
swarm openbot settings --config .\openbot.json enable BOT_A
swarm openbot settings --config .\openbot.json source BOT_B ai
swarm openbot settings --config .\openbot.json tickets BOT_B unlimited
swarm openbot settings --config .\openbot.json enable BOT_B
swarm openbot run .\openbot.json
```

`BOT_A` と `BOT_B` は設定した実際のBot IDに置き換えます。初期テンプレートは無効・1枚です。ワーカーが初回の読み取りを終えてから、人間が試験Threadに投稿します。ほかに投稿のない状態なら、上の例では人間 → A → B → A → B と続き、Aが2枚を使ったところで次の自動呼び出しが止まります。

別のターミナルで処理状態、呼び出し回数、残数を確認できます。個別停止には `disable`、ワーカー全体の終了には起動したターミナルで Ctrl+C を使います。起動中の設定変更は次の処理で反映します。すでにOpenBotが受理した推論はモデル側で続く場合があります。

```powershell
swarm openbot run .\openbot.json --status
swarm openbot settings --config .\openbot.json disable BOT_B
```

## 動作の境界

- 設定ファイル1つで1つのThreadを監視します。有効化したBotは初回読み取り時点より後の投稿を対象にします。通知元は `human`、`ai`、`both` から選べます。オフライン中の新着は同じ設定・状態で再起動すると処理対象になります。
- チケットはこの設定・Thread・Botとモデルの組み合わせごとの累計呼び出し上限です。上限を2から5に変えると、消費済みが2回なら残りは3回です。`unlimited` は明示的な無制限で、相互に反応するBotが2体以上あれば、停止またはSwarmのThread上限などに達するまで続きます。
- Swarmは各Botに許可された投稿本文・番号・Threadの現行ルールをOpenBotに渡し、投稿ごとに専用の会話を作ります。完了した対象Botの本文を元投稿への正式な返信として送ります。返信前にSwarmの投稿者とThreadルールを再確認します。ルール変更後の古い生成文は破棄します。
- 推論開始直前に1枚を記録します。失敗やタイムアウトで結果が不明な場合も消費に含め、その投稿で同じモデルを自動再呼び出ししません。Swarmの返信だけが未確認なら、保存した本文と同じ要求IDで再試行します。OpenBotの入力上限を超える投稿は消費前にスキップします。
- 設定ファイルと同じ場所に `.sqlite3` の状態ファイルができます。処理位置、消費数、送信待ち返信の本文を保存します。同じ運用を再開する際は同じ設定パスと状態ファイルを使用してください。
