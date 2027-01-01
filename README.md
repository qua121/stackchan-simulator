# スタックチャン 動力学シミュレータ

[English guide](README.en.md)

> **対応言語:** 正式に対応する言語は日本語だけです。画面、コマンドの説明、文書は日本語で作っています。
> 英語を話す方のために、参考訳として英語の案内（[README.en.md](README.en.md)）と、ダッシュボードの
> 英語表示（「メニュー」で切り替え）を用意しています。
>
> **Language support:** Japanese is the only officially supported language. The
> [English guide](README.en.md) explains the setup and the main features, and the dashboard can be
> switched to English under “メニュー (Menu)”.

M5Stack 卓上ロボット **スタックチャン**（Stack-chan / ｽﾀｯｸﾁｬﾝ）の
MuJoCo 動力学シミュレータです。2 自由度（パン／チルト）の頭部モデル、質量分布、
関節可動域（ROM）、サーボのトルク／速度制限は、物理パラメータ同定レポート
（リポジトリには同梱しない内部資料）に基づいています。

> **本プロジェクトは非公式です。** Stack-chan 本体プロジェクトおよび各権利者とは
> 別個に、独立して開発されています。

ｽﾀｯｸﾁｬﾝは[ししかわ](https://x.com/stack_chan)（石川真也）氏が開発、公開している、
手乗りサイズのコミュニケーションロボットです。
作品ページ: <https://github.com/stack-chan/stack-chan>

デフォルト構成：**M5Stack CoreS3 + Feetech SCS0009**（標準モデル、合計 187.2 g）。

## セットアップ

[uv](https://docs.astral.sh/uv/) が必要です。依存パッケージは `.venv` に
インストールされます。

```sh
git clone https://github.com/qua121/stackchan-simulator.git
cd stackchan-simulator
uv sync
```

## 実行方法

```sh
# Web ダッシュボード（日本語 UI）-> http://127.0.0.1:8000 が開きます
uv run python scripts/run_web_dashboard.py

# 実機互換モード: ダッシュボード(:8000) + AI_StackChan2 互換 API(:80) を同時起動
uv run python scripts/run_device_emulator.py

# パン／チルトのスライダー付きインタラクティブビューア（操作パネル）
uv run python scripts/run_gui_manual.py

# PD ステップ応答デモ -> artifacts/pd_step_response.png を保存
uv run python scripts/run_pd_demo.py --no-show

# 注視 IK：頭部が移動するターゲットを追従
uv run python scripts/run_gaze_demo.py             # ビューア表示
uv run python scripts/run_gaze_demo.py --headless  # 数値サマリのみ

# テスト（画面のテストは Node.js があるときだけ動きます）
uv run pytest
```

macOS では、ビューアを開く2つ（`run_gui_manual.py` と、`--headless` のない `run_gaze_demo.py`）を、
`uv run python` の代わりに `uv run mjpython` で起動します（MuJoCo の決まりです）。

上記の CLI スクリプトの出力は、サーバーの動作の記録を除いて日本語です。`run_pd_demo.py` はグラフの
ラベルも日本語で描画します（パソコンに入っている日本語フォントを使用）。

| オプション | 使えるスクリプト |
|---|---|
| `--profile {report,m5stack,rt,cad}`（機体構成） | `run_web_dashboard.py`、`run_device_emulator.py`、`run_gui_manual.py` |
| `--servo {SCS0009,SG90,RS304MD,XL330-M288-T}`（サーボ） | `run_gui_manual.py`、`run_pd_demo.py`、`run_gaze_demo.py`（ダッシュボードでは画面で選びます） |
| `--app`、`--server-url`、`--chat-url`、`--chat-config-url`（製品版のアプリと接続） | `run_web_dashboard.py` |
| `--firmware`、`--speed`、`--like-device`、`--no-idle-motion` | `run_device_emulator.py` |
| `--camera`、`--no-browser`、`--no-memory` | 上の2つの両方 |

ほかのオプションは `--help` で確認できます。ポートがほかのプログラムに使われているときは、`--port` で
変えられます。`run_device_emulator.py` では、`--port` が互換 API、`--dashboard-port` がダッシュボードの
ポートです。

## Web ダッシュボード

`uv run python scripts/run_web_dashboard.py` を実行すると、日本語の Web UI が
起動し、ブラウザで <http://127.0.0.1:8000> が開きます。以下の機能があります。

- three.js によるロボットのリアルタイム 3D 表示
- スライダーによる手動パン／チルト操作
- 待機モード（実機のように首をときどき動かす。製品版以外はスライダーの角度が中心）
- 注視 IK ターゲティング（ターゲットをクリック／ドラッグして頭部に追従させる）
- サーボのストール（停動）限界を基準としたトルクゲージ付きのライブテレメトリ
- PD ゲイン（kp／kv）の調整
- セッションの録画・再生と CSV エクスポート（`pan`、`tilt` などの角度はラジアン、`gaze_err` だけは度）
- 通信ログ（外部のアプリが送った内容と、返した応答を確認できる）
- 英語表示（右上の「メニュー」の「言語 / Language」のタブで切り替え。選んだ言語はブラウザに残る）

英語表示は参考訳です。本体の画面の文、発話、エラーの詳しい説明、コマンドの出力は日本語のままです。
英語にすると、「マイクで話す」は英語を聞き取り、日本語を含まない文は英語の声で読みます。

通信ログには、AI_StackChan2 互換 API、MCP ツール（`/mcp`）、遠隔操作サーバー、
無線の代わりの接続との通信が新しい順に並び、項目を押すと内容を表示します。最新の200件を保持し、
`/api/traffic.json` から取り出せます（こちらは古い順）。本文は先頭の4,000バイトまでで、API キーの設定
（`/apikey_set`、`/config`）やパスワードを含む内容と、遠隔操作の接続確認（PING）は記録しません。本体が
読まずに応答した本文は空欄になります。ログには会話の
内容も残るため、書き出したファイルを人に渡すときは中身を確認してください。

物理演算・逆運動学・制御はすべて既存の Python コード
（`params.py` / `robot.py` / `controller.py` / `ik.py` / `sim.py`）で実行され、
ブラウザは描画のみを担当します。ダッシュボードは FastAPI + WebSocket の
バックエンドでこれらのモジュールを再利用します。運動学情報は
`/api/model`（`params.py` から導出）から配信され、three.js はローカルに同梱
（実行時の CDN 参照なし、MIT ライセンス）、UI には BIZ UDPGothic フォントを
（システムで利用可能な場合に）指定しています。フォントファイルは同梱しません。

### M5Stack 製品版の機体構成

「機体構成」で「M5Stack 製品版」を選ぶと、公式ファームウェアの可動範囲（左右 ±128 度、
上下 3〜87 度）と首の動き方を使います。手動制御に、公式と同じ 0〜1000 の速度指定が
加わります。顔も公式の既定の顔（位置、大きさ、表情、瞬き、呼吸、口の動き）になります。
話していないときは、公式の待機中と同じく、2〜6 秒おきに目と口が少し動きます。待機モードでは
4〜8 秒おきに首を別の方向へ向けます（公式の設定「中」。頻度の設定はありません）。

形は、M5Stack が公開している製品版と CoreS3 の STL を組み立てたものです。3D 表示と
重心や慣性の計算の両方に使います。LED は本体の上の角にある導光部でも光ります。
推定や未確認の点は次のとおりです。

- 組み立て位置は、公開図面ではなく、部品どうしの穴やピンの位置から求めました。幅 54.0 mm
  と奥行き 61.5 mm は公式値と一致しますが、高さは 69.1 mm で、公式値の 70.5 mm より
  1.4 mm 低くなります（差の理由は不明）。
- 台座、首、頭への重さの配分は rostack-chan に基づく推定です。それぞれの中では、部品の
  体積に応じて配分します。サーボ、電池、基板の位置は反映していません。
- 台座の前後の向き、画面の上下の位置、LED の並び順（前から順）は推定です。

頭のタッチと、本体を振る動作も試せます。「頭のタッチと振る動作」の欄で、3か所の
センサーをなぞると喜んで首を動かし、「本体を振る」を押すと目を回します。反応の内容と
時間は公式ファームウェアの AI 会話画面と同じです。違う点は次のとおりです。

- 飾り（ハート、ほほ、渦巻きの目）は、公式の画像ではなく描き起こしたものです。
- 振る動作は加速度を計算せず、「振った」という結果だけを伝えます。
- 3か所のどちらが顔側かは、公開資料では確認できていません。
- 遠隔操作サーバーにつないでいる間は、公式の遠隔操作の画面と同じく反応しません。

### M5Stack 製品版の MCP ツール

製品版の本体が持つ MCP ツールのうち、ロボット操作用の6つと、音量などの共通の9つを
`http://127.0.0.1:8000/mcp` で使えます。名前、引数、応答の形は公式ファームウェアと
同じです。ロボット操作用の6つは、説明文も同じです。

```sh
uv run python scripts/run_web_dashboard.py --profile m5stack
claude mcp add --transport http stackchan http://127.0.0.1:8000/mcp   # Claude Code から使う例
```

| ツール | 役割 |
|---|---|
| `self.robot.get_head_angles` | 首の角度を読む（1度単位、左がプラス） |
| `self.robot.set_head_angles` | 首を動かす（`yaw`、`pitch`、`speed`。省いた軸は動かさない） |
| `self.robot.set_led_color` | 本体の LED 12個を同じ色にする（`red`、`green`、`blue`、各 0〜168） |
| `self.robot.create_reminder` | リマインダーを作り、番号を返す |
| `self.robot.get_reminders` | 動作中のリマインダーを一覧にする |
| `self.robot.stop_reminder` | 番号を指定してリマインダーを止める |
| `self.get_device_status` | 音量、画面、電池、通信の状態を読む |
| `self.audio_speaker.set_volume` | 音量を変える（`volume`、0〜100。再起動しても残る） |
| `self.screen.set_brightness` | 画面の明るさを変える（`brightness`、0〜100。再起動しても残る） |
| `self.screen.set_theme` | 画面のテーマを選ぶ（`theme`、`light` か `dark`。実機と同じく顔は変わらない） |
| `self.camera.take_photo` | 写真を撮り、`question` への答えを画像の説明サービスから受け取る |
| `self.get_system_info` ※ | チップ、ファームウェア、画面、通信の情報を読む |
| `self.reboot` ※ | 1秒後に会話サーバーから切断し、その1秒後に再起動する |
| `self.upgrade_firmware` ※ | `url` のファームウェアに更新し、再起動する。結果は画面に出る。進み具合は、失敗したときだけ最後に出る（実機と同じ） |
| `self.screen.get_info` ※ | 画面の大きさを読む |
| `self.screen.snapshot` ※ | 今の画面を JPEG にして `url` に送る（`quality`、1〜100、既定は80） |
| `self.screen.preview_image` ※ | `url` の画像（PNG だけ）を6秒間、画面に出す |
| `self.assets.set_download_url` ※ | 素材の入手先を保存する（保存だけで、読み込みはしない） |

※ 利用者向けのツールです。実機と同じく、`tools/list` に `withUserTools: true` を付けたときだけ
一覧に出ます。

実機と違う点:

- 実機のツールは会話サービス xiaozhi との接続を通して使われます。HTTP で直接つなぐ
  方法はシミュレータ独自のものです（MCP の Streamable HTTP）。
- ファームウェアの更新は、ファイルを取り込んで壊れていないかを調べ、再起動するところまでです。
  書き込みはせず、再起動後もシミュレータは変わりません。
- 写真の代わりに、テスト用の画像か、`--camera` で選んだ画像（320×240）を送ります。送り先は、
  実機と同じく `initialize` の `capabilities.vision`（`url` と `token`）で受け取ります。指定が
  なければ、写真を画面に出したあとエラーを返します。
- `self.screen.snapshot` は、ダッシュボードを開いたブラウザが描いた画面を送ります。開いて
  いなければエラーを返します。
- 共通の9つの説明文は、同じ意味でこのプロジェクトが書いたものです。
- 通信の状態、MAC アドレス、ファームウェアの版などは仮の値です。
- 音量は、ダッシュボードから出る会話の声と通知の音の大きさに反映します。
- 待機モードでは、首を動かしても待機中の動きが続き、数秒後に別の向きへ動きます（実機と同じ）。
  注視モードでは手動モードに切り替わります。
- 会話サーバーとの会話中は、首が普段の約6分の1の速さで動きます（公式コードの更新間隔どおり）。
- リマインダーの通知、写真のシャッター、警告、エラー、更新の音は、公式の音ではなく、このプロジェクトが作った音です。
  ブラウザの決まりで、ページを一度クリックするまで鳴りません。

`set_head_angles` の説明文には左がマイナスとありますが、公式の Arduino 用ライブラリの
例では左がプラスです。シミュレータは左をプラスとして動かします。実機では未確認です。

### M5Stack 製品版のカメラに、好きな画像を写す

`--camera` に画像のファイルを指定すると、写真（`self.camera.take_photo`）と、遠隔操作の映像に使います。顔の検出や、
写真の説明を使うアプリを試せます。

```sh
uv run python scripts/run_web_dashboard.py --server-url http://127.0.0.1:12800 --camera face.jpg
```

JPEG や PNG などを読めます（PNG は 2,500 万画素まで、16ビットの白黒は不可）。中央を 4:3 に切り取り、実機と同じ 320×240 の JPEG にして送ります。動いている間に
ファイルを差し替えると、次の1枚から変わります。首を動かしても、写る範囲は変わりません。自動テストでは
`Emulator(profile="m5stack", camera_file="face.jpg")` とします。

### M5Stack 製品版の眠り

電池で動いているとき（「充電中」が切のとき）は、会話のない状態が5分続くと眠ります。眠そうな顔で
「Zzz…」と出し、首を下げます。会話を始めるか、「充電中」を入れると起きます。頭をなでても
起きません。長い試験で眠らせたくないときは「充電中」を入れてください。

実機は、設定した時間（既定は10分）が過ぎると電源も切れます。シミュレータの電源は切れません。

### M5Stack 製品版の会話（xiaozhi）

製品版の会話は、[xiaozhi](https://github.com/78/xiaozhi-esp32) の会話サーバーにつないで行います。
シミュレータも同じ手順で、本体としてサーバーにつなげます。自分で動かすサーバーを、実機なしで
試すためのものです。

```sh
uv run python scripts/run_web_dashboard.py --chat-url ws://サーバー/xiaozhi/v1/
```

ダッシュボードの「会話サーバーとの会話」で「顔を押す」と、つないで聞き取りを始めます。話している
間に押すと話を止めるよう頼み、聞き取り中に押すと会話を終えます。答えの文、表情、口の動き、LED は
実機と同じように変わり、サーバーから MCP ツールも呼べます。写真の説明を待つ間など、ツールの実行中に
届いた発話の開始や、画面を押した操作は、実機と同じく終わってから処理します。`alert` の `status` が
`Standby`、`Listening...`、`Speaking...` なら、LED と口もその状態になります。`--chat-token` を付けると、認証の
文字列を送ります。

実機は、起動時に設定サーバーへ本体の情報を送り、会話サーバーの接続先を受け取ります。自作の設定サーバーを
試すときは、`--chat-url` の代わりにその URL を指定します。指定しない限り、外部の設定サーバーには
問い合わせません。

```sh
uv run python scripts/run_web_dashboard.py --chat-config-url http://サーバー/xiaozhi/ota/
```

答えの `websocket` の `url`、`token`、`version`（音の形式）、`activation` の `challenge`、`firmware` の
`force` を実機と同じように使います。答えがないときは10秒後から、間隔を倍にしながら10回まで聞きます。

実機と違う点:

- MQTT には対応していません。設定サーバーが MQTT も返すと実機はそちらを選びますが、シミュレータは
  WebSocket を使い、警告を出します。
- 設定サーバーが登録の番号（`activation` の `code`）を返すと、実機は設定アプリで起動し直します。シミュレータは
  番号を画面に出します。登録してから顔を押すと、もう一度問い合わせます。
- 設定サーバーに送る情報のうち、MAC アドレスは 0 だけで、版は `0.0.0-simulator` です。新しい版が返っても、`force` が
  なければ更新しません。`server_time` で時計を合わせることもしません。問い合わせの失敗の理由の文も、実機とは違います。
- マイクと声はブラウザで扱い、WebCodecs のあるブラウザ（Chrome、Edge など）が必要です。「マイクの
  音を送る」を選ばないと、無音を送ります。
- 声での呼びかけ（ウェイクワード）には対応していません。サーバーからの通知（`notify`）は、実機でも WebSocket では
  再生されません（待機中だけの機能で、そのとき WebSocket は閉じています）。
- 遠隔操作（`--server-url`）とは同時に使えません。実機でも、どちらか一方のアプリだけが動きます。

### M5Stack 製品版の遠隔操作

製品版の本体は、AVATAR アプリを開いている間、遠隔操作サーバーへ WebSocket でつなぎ、
スマートフォンのアプリからの命令を受け取ります。シミュレータも同じ手順で、本体として
サーバーにつなげます。サーバー側のプログラムを、実機なしで試すためのものです。

```sh
uv run python scripts/run_web_dashboard.py --server-url http://127.0.0.1:12800
```

接続先は `{URL}/stackChan/ws?deviceType=StackChan` です。切れたときは5秒おきにつなぎ直します。

| 種類 | 命令 | シミュレータの動作 |
|---|---|---|
| `0x03` | ControlAvatar | 目と口の位置、回転、開き具合、大きさを変える |
| `0x04` | ControlMotion | 首を動かす（速度指定、ばね指定に対応） |
| `0x02` | JPEG | 届いた映像を覚え、映像モードの間、顔の上に出す（読めない絵とプログレッシブ形式は無視） |
| `0x05` `0x06` | カメラの開始と停止 | 本体と同じ文を返し、映像（JPEG）を0.35秒おきに送る |
| `0x07` | TextMessage | 吹き出しを6秒出し、口を2秒動かす。hello、hi、love で喜ぶ |
| `0x09` `0x0C` | 着信と、相手が切った知らせ | 着信の画面を出す、通話の画面を閉じる |
| `0x0D` `0x0E` | 本体の名前の設定と取得 | 覚えて、再起動しても残す |
| `0x10` | Ping | `0x11` を返す |
| `0x12` `0x13` | 映像モードの開始と終了 | 届いた映像を出す、隠す。その間、送る映像は0.7秒おきになる |
| `0x14` | DanceSequence | 顔、首、LED を順に動かす |
| `0x1B` | AppLanAddress | 書かれた住所（`{"port": 45678, "ip": ["192.168.1.5"]}`）のアプリに直接つなぐ |

`0x1B` を受け取ると、本体は `ws://住所:ポート/ws` にもつなぎます。つながっている間、映像はアプリに
直接送り、切れるとサーバー経由に戻して2秒おきにつなぎ直します。直接の接続では、公式と同じ
20バイトの見出しが付いた形式を使います（`web/m5stack_lan.py`）。

着信に出る、断る、切る操作と、画面を押してダンスを止める操作は、ダッシュボードの
「本体の画面（遠隔操作）」のボタンでできます。10秒間サーバーから何も届かないと、実機と同じく
画面に `Heartbeat Timeout` と出ます。この文は、押すか12秒たつと消えます。

命令は実機と同じく20ミリ秒ごとにまとめて処理します。その間に届いた命令が16個か 256 KB を超えると、
超えた分は捨てます。続けて送りすぎると、実機でも一部が失われます。

実機と違う点:

- カメラの映像の代わりに、時刻と首の角度を書いたテスト用の画像か、`--camera` で選んだ画像（320×240）を送ります。
- 通話は画面と応答（`0x0A` 断る、`0x0B` 出る、`0x0C` 切る）だけで、声は流れません（公開されている公式コードでも、本体は通話の音声を扱いません）。
- 音声には対応していません。
- 首を手で動かす操作は、手動制御の「首を手で持つ」で試せます。止まっている首は放した角度に残り、上下に動いている
  間に止めると約0.2秒であきらめて、リセットするまでその先へは動きません。押さえられたことは、実機の電流や負荷の
  値の代わりに、首が目標から遅れて止まっていることで見分けます。
- 左右の連続回転（`{"yawServo": {"rotate": 500}}`、±1000 まで）の速さは、値に比例し、1000 でサーボの
  無負荷の最高速になるとみなします。実機での速さは確かめていません。
- 実機の AVATAR アプリの文字には日本語が入っていないため、日本語の吹き出しや相手の名前は実機では
  正しく出ません。シミュレータでは読めるように出します。
- 認証には、公開されているコードをビルドしたときと同じ固定の文字列 `hi-stack-chan` を送ります。
  M5Stack が運営するサーバーや、認証を有効にした公式サーバーにはつながりません。

#### 手元の中継サーバー

アプリ側のプログラムを試すときは、付属の中継サーバーを使えます。アプリと本体の間で、
公式サーバーと同じ決まりで命令を受け渡します。データベースや鍵は要りません。

```sh
uv run python scripts/run_remote_relay.py                                             # 中継サーバー (:12800)
uv run python scripts/run_web_dashboard.py --server-url http://127.0.0.1:12800        # 別の端末で
```

アプリ側は `ws://127.0.0.1:12800/stackChan/ws?deviceType=App&deviceId=好きな名前` に
つなぎます。首を左へ 30 度、上へ 40 度向ける例です。

```python
import asyncio, json
from websockets.asyncio.client import connect

URL = "ws://127.0.0.1:12800/stackChan/ws?deviceType=App&deviceId=sample"
MAC = b"0" * 12  # 動かす本体（中継サーバーの既定値）

async def main():
    async with connect(URL) as ws:
        command = {"yawServo": {"angle": 300, "speed": 500},
                   "pitchServo": {"angle": 400, "speed": 500}}
        payload = MAC + json.dumps(command).encode()
        await ws.send(b"\x04" + len(payload).to_bytes(4, "big") + payload)

asyncio.run(main())
```

15 秒以上何も送らないクライアントは切断されます。つなぎ続けるときは、5秒おきに届く
Ping（`0x10`）に `0x11` を返してください。公式サーバーと同じく、音声の開始（`0x18`）を2回送ったアプリには
音声が2つずつ届き、長さの値が実際よりずっと大きいメッセージ（バイトの順番の間違いなど）を送ると切断されます。

公式サーバーと違う点:

- 認証はありません。`Authorization` は見ず、本体は URL の `mac`（12 文字、省くと 0 が
  12 個）で区別します。既定では、このパソコンの中からだけつなげます。
- 同じ本体やアプリがつなぎ直すと、古い接続を切って新しい接続に切り替えます。公式サーバーは古い接続を残し、
  それが切れたときに新しい接続も切ります。
- 本体の名前は、中継サーバーを通して最後に設定されたものを返します（終了すると消えます）。
- 遠隔操作以外の HTTP API（投稿、ダンスの保存など）はありません。

### M5Stack 製品版の無線のアプリ（ESP-NOW と BLE）

製品版の ESPNOW.REMOTE（ESP-NOW の遠隔操作）、DANCE（Bluetooth で動かす）、SETUP の Wi-Fi の設定を開いた状態にできます。
パソコンからは同じ電波を出せないので、WebSocket が電波の代わりをします。中身は実機のプログラムが受け渡すものと同じです。
コントローラーやスマートフォンのアプリの、命令を作る部分を試せます。

```sh
uv run python scripts/run_web_dashboard.py --app espnow     # 受ける側、チャンネル 1、番号 1
uv run python scripts/run_web_dashboard.py --app dance
uv run python scripts/run_web_dashboard.py --app setup      # Wi-Fi の設定
```

**ESP-NOW:** `ws://127.0.0.1:8000/radio/espnow?channel=1` に、1つの電波を1つのバイナリのメッセージで送ります。

| バイト | 内容（小さい桁が先） |
|---|---|
| 0 | 宛先の番号（0 は全員） |
| 1〜2 | 左右の角度（0.1 度単位、左がプラス、-1280〜1280） |
| 3〜4 | 上下の角度（0.1 度単位、30〜870） |
| 5〜6 | 速さ（0〜1000） |
| 7 | レーザー（0 以外で点灯） |

同じチャンネルにつないだ全員に届きます。`--espnow-role sender` では、首の角度を 50 ミリ秒ごとに
送ります。番号（受ける側は 1〜254、送る側は 0〜254）とチャンネルは
`--espnow-id` と `--espnow-channel` で選びます。

製品版は電波を ESP-IDF の `espnow` 部品で送るため、本物の電波では、この8バイトの前に部品の見出しが付きます
（AI_StackChan_Ex の受信処理では 20 バイト）。シミュレータがやりとりするのは、見出しを除いた中身です。

**BLE:** `ws://127.0.0.1:8000/radio/ble` につなぐと接続したことになり、はじめに広告の内容が届きます。
書き込みと読み出しは JSON で、値は base64 です。

```json
{"op": "write", "characteristic": "e2e5e5e4-1234-5678-1234-56789abcdef0", "value": "eyJsZWZ0UmdiQ29sb3IiOiIjRkYwMDAwIn0="}
{"op": "read", "characteristic": "e2e5e5e4-1234-5678-1234-56789abcdef0"}
```

| 特性（先頭の8文字） | 内容 |
|---|---|
| `e2e5e5e1` | 首。遠隔操作の ControlMotion と同じ JSON |
| `e2e5e5e2` | 顔。ControlAvatar と同じ JSON |
| `e2e5e5e3` | 設定。SETUP だけで使う。DANCE では書けるだけ |
| `e2e5e5e4` | LED。`leftRgbColor`、`rightRgbColor`（`"#RRGGBB"`）と、変わる秒数 `leftRgbDuration`、`rightRgbDuration` |
| `00002a19` | 電池の残り。公式コードと同じく、いつも 96 |

答えの `status` は 0 なら成功、ほかは BLE のエラー番号です。1回に書けるのは 512 バイトまでで、
長い JSON は公式と同じ 10 バイトの見出しで分けて送ります。

通知は、特性ごとに `{"op": "subscribe", "characteristic": …}` を送ると届くようになります
（止めるときは `unsubscribe`）。`{"op": "notify", …}` の形で、ほかの答えより先に届くこともあります。

自動テストでは `Emulator(profile="m5stack", product_app="dance")` のように指定します。

**Wi-Fi の設定（SETUP）:** スマートフォンのアプリが、BLE で Wi-Fi の名前とパスワードを渡す部分です。
広告するサービスは `e2e5e5ff-…` に変わり、`e2e5e5e3`（設定）に JSON を書くと、同じ特性の通知で答えます。

| 命令（`cmd`） | 動作 |
|---|---|
| `setWifi` | `data` の `ssid` と `password` でつなぐ。`frequency` に 4900 以上（MHz）を付けると、見つからないときに 5 GHz だと説明する |
| `getWifiStatus` | 今の状態を通知する |
| `handshake` | 合言葉を通知する。公開コードの値で、M5Stack が配る版では違う可能性がある |

通知は `{"cmd":"notifyState","data":{"type":…,"state":…}}` で、`type` は 0 接続中、1 接続ずみ、2 失敗、
3 未接続、4 合言葉です。失敗には `errorCode`、`errorMessage`、`reason`、`sdkError`、`ssid` が付きます。
それまでの一番長い書き込みより長い通知は、同じ 10 バイトの見出しで分けて届きます。

パソコンの Wi-Fi には触れず、周りの Wi-Fi は `--wifi` で決めます。繰り返して指定でき、3つ目で不具合を
起こせます。指定がなければ、名前 `stackchan-test`、パスワード `password` の1つだけです。

```sh
uv run python scripts/run_web_dashboard.py --app setup --wifi home secret --wifi office "" no_dhcp --wifi cafe "" 5
```

| 3つ目の値 | 起きること |
|---|---|
| `5ghz` | 本体から見えない |
| `no_dhcp` | つながるが番地をもらえず、30 秒で失敗する |
| `silent` | 返事がなく、30 秒で失敗する |
| 1〜255 | ESP-IDF の理由の番号（`wifi_err_reason_t`）で断られる |

つながると画面が 3 から数え、本体が再起動して BLE の接続が切れます（その後はアプリを開いていない状態です）。
つながった名前は `/api/status.json` の `wifi_ssid` に出ます。パスワードは保存せず、通信ログにも残しません。
つながるまでの時間（1回に約1秒）と、違うパスワードに返る番号は実機で確かめていません。

自動テストでは `Emulator(profile="m5stack", product_app="setup", wifi_networks=[("home", "secret")])` とします。

実機と違う点: 役割やチャンネルを選ぶ画面と、ペアリングはありません。電波の強さや取りこぼしは
再現しません。レーザーは、つないだときに点くことを画面の文で知らせるだけです。

## 実機互換モード（AI_StackChan2 HTTP API）

`run_device_emulator.py` は、外部アプリが実機の「AIスタックチャン」と誤認して
通信できるよう、[robo8080/AI_StackChan2](https://github.com/robo8080/AI_StackChan2)
の受信側 HTTP API（実機はポート 80）を再現します。`/face` や `/speech` を送ると、
ブラウザ上の顔（表情・口パク）と 3D 機構にそのまま反映されます。

```sh
curl "http://127.0.0.1/speech?say=こんにちは"
curl "http://127.0.0.1/face?expression=1"   # 1=happy
```

80 番のポートを開けないとき（権限がない Linux や、ほかのサーバーが使っている Windows など）は、`--port 8080` のように変え、`http://127.0.0.1:8080/…` に送ります。

| エンドポイント | メソッド | 役割 |
|---|---|---|
| `/` , `/inline` | GET | 簡易応答 |
| `/speech?say=&voice=` | GET | 発話（吹き出し＋口パク） |
| `/face?expression=0-5` | GET | 表情（0=neutral,1=happy,2=sleepy,3=doubt,4=sad,5=angry） |
| `/chat?text=&voice=` | GET | 会話（任意の LLM 連携、未設定時はエコー） |
| `/setting?volume=&speaker=&led=` | GET | 音量・スピーカ・LED 設定 |
| `/role` `/role_set` `/role_get` | GET/POST/GET | キャラクター設定（`/role_set` は本文をそのまま役割として読む） |
| `/apikey` `/apikey_set` | GET/POST | APIキー設定（`openai` / `voicevox` / `sttapikey`。省いたキーは空になる） |

`/role_set` は実機と同じく、フォーム形式で送ると役割が空になります。curl では
`Content-Type` を指定してください。`/setting` で `volume` を省くと、実機と同じく
音量は 180 に戻ります。

```sh
curl -H "Content-Type: text/plain" --data "あなたは猫です" "http://127.0.0.1/role_set"
```

要求の読み方も実機に合わせています。普通の Web サーバーと違う点は次のとおりです。

- `%26` と `%3D` も引数の区切りになります。`&` を含む文は送れません。
- 本文のない POST では、URL の引数ではなく、前の要求の引数が使われます。
- 本文は `Content-Length` が必要です。フォームの `boundary` を引用符で囲むと、応答せずに
  切断します。
- 1つの接続で1つの要求に答えて切断します。相手が待つのをやめた要求も、後で処理します。

実機と同じく、音量、声、`led` の値、役割と、M5Stack 製品版の本体の名前とサーバーに名乗る番号 (UUID)、
ウェイクワードを登録したかどうかは、終了しても
`artifacts/device_memory.json` に残り、次の起動で使います（暗号化されません）。初期値から
始める場合は `--no-memory` を付けるか、このファイルを消してください。実機と違い、
`/apikey_set` の API キーは保存しません。`run_web_dashboard.py` でも同じです。

実機の画面を押す操作は、ダッシュボードの「本体の画面」と「マイクで話す」で試せます
（M5Stack 製品版の構成を除く）。独り言（40〜69 秒おきに決まった言葉を LLM に送って答えを話す）、
電池残量の読み上げ、首の正面への固定、音声での会話、
ウェイクワードの登録と切り替えです。考え中や聞き取り中は、実機と同じく
ほかの操作に反応せず、API の応答を待たせます。独り言は、LLM を設定していると止めるまで
呼び出し続けるため、料金にご注意ください。ウェイクワードは声では聞き分けず、「ウェイクワードを話す」の
ボタンが、登録した言葉を話したことになります。

起動時は待機モードで、実機のように首を左右15度、上下10度の範囲で動かします。止める場合は
`--no-idle-motion` を付けるか、ダッシュボードで「手動」を選んでください。

発話中は笑顔になり、終わると通常の表情に戻ります。実機と同じく要求は1つずつ処理し、
**発話が終わるまで次の要求への応答を待たせます**。発話時間は文字数からの概算です。
接続も1つずつ扱います。つないだまま何も送らない相手は1秒で、応答の後も切らない相手は2秒で本体が切り、
それまでほかの接続を待たせます。
`/chat` は直近の会話履歴も LLM に送り、待つ間は「考え中…」と表示します。LLM の呼び出しに
失敗すると「わかりません」、応答を読み取れないと「エラーです」と答えます。履歴は `/role_set` で消えます。

実機は音声合成の外部サービスを使うため、サービスが止まると話せません。ダッシュボードの「音声合成を失敗させる」
（Python からは `Emulator` の `set_speech_fails(True)`）で、そのときの動きを試せます。`/speech` は `OK` を返して
笑顔のまま何も話さず、`/chat` は1度答えたあと `busy` を返し続けます。サービスが戻っても、`/speech` などで
何かを話し終わるまでは `busy` のままです。

実機が LLM の応答を読み込む領域は 2000 バイトしかないため、日本語でおよそ300字を超える答えは
「エラーです」になります。シミュレータも同じにしています。長い答えが返るときは、役割に
「短く答えて」などと書いてください。
役割と履歴を合わせた送る側の領域も 10240 バイトで、入りきらない文は、エラーなしで空になります。日本語なら、
役割と最近の会話 (最大で10文) を合わせておよそ3000字です。役割は2000字までを目安にしてください。

各ルートと `/face` のインデックス→表情の対応は、AI_StackChan2 の公開実装を
**参考に**、互換性確認のため本プロジェクトで**独自実装**したものです（実機の
ソースコードやアセットは含みません）。`/chat` を実際の AI 応答にするには、
OpenAI 互換の LLM バックエンドを環境変数で設定します（AnythingLLM の Generic
OpenAI / OpenAI / M5 LLM Module 等）。

```powershell
# Windows (PowerShell)
$env:STACKCHAN_LLM_BASE_URL = "http://localhost:3001"   # 例: AnythingLLM
$env:STACKCHAN_LLM_API_KEY  = "..."
$env:STACKCHAN_LLM_MODEL    = "gpt-4o-mini"
```

```sh
# macOS、Linux
export STACKCHAN_LLM_BASE_URL="http://localhost:3001"
export STACKCHAN_LLM_API_KEY="..."
export STACKCHAN_LLM_MODEL="gpt-4o-mini"
```

URL の終わりに `/v1` は付けません（`/v1/chat/completions` を足して送ります）。鍵がないと LLM を使わず、
入力をそのまま返します。鍵の要らないサーバーでも、何か値を入れてください。答えが「わかりません」や
「エラーです」になる理由は、端末と通信ログに出ます。

#### 不便な動きも実機に合わせる

次の5つは、開発しやすいように実機と変えています。実機に入れる前の最後の確かめには、
`--like-device` を付けて起動すると、実機と同じになります。

| | 付けない（既定） | `--like-device` |
|---|---|---|
| 役割を一度も設定していないときの会話 | 答える | 「わかりません」と答える。一度 `/role_set` を送れば（空でもよい）答える |
| 話している文 | 吹き出しに出す | 出さない。話した文は `/api/status.json` の `last_speech` で分かる |
| LLM に送る鍵 | 環境変数の `STACKCHAN_LLM_API_KEY` | `/apikey_set` の `openai`。送るまでは環境変数の鍵 |
| 「マイクで話す」の録音 | 話し終わるまで（ブラウザが決める） | 必ず 3.75 秒。長い話は途中で切れ、短い話でも待つ |
| `/` の本文 | 使える API の一覧 | 実機と同じ挨拶 |

`/apikey_set` の鍵は、`STACKCHAN_LLM_BASE_URL` に指定したサーバーにだけ送ります。指定がなければどこにも
送りません。このときの `STACKCHAN_LLM_API_KEY` は省けます。鍵は付けても保存しないので、起動するたびに送ってください。
`Emulator` と `stackchan_options` では `like_device=True` です。AI_StackChan_Ex で変わるのは録音の長さだけで、
製品版の動きは変わりません。
それでも残る違いは、鍵を保存しないこと、VOICEVOX の音を鳴らさないことなどです。

### AI_StackChan_Ex の API を使う

`--firmware ai-stackchan-ex` を付けると、AI_StackChan2 の後継の
[ronron-gh/AI_StackChan_Ex](https://github.com/ronron-gh/AI_StackChan_Ex) の HTTP API になります。

```sh
uv run python scripts/run_device_emulator.py --firmware ai-stackchan-ex
```

| エンドポイント | メソッド | 役割 |
|---|---|---|
| `/` `/config.html` `/personalize.html` | GET | 設定のページ |
| `/speech?say=` `/face?expression=0-5` `/inline` | GET | 発話、表情、簡易応答 |
| `/chat?text=` | GET | 会話。答えの文は応答に含まれません |
| `/role_set` `/role_get` | POST/GET | 役割（文字だけで返します） |
| `/memory_get` `/memory_clear` | GET | 長期記憶 |
| `/config` `/config/restart` | GET・POST/POST | 設定の読み書きと再起動 |

AI_StackChan2 と違い、`/speech` と `/chat` は**話し終わってから**応答し、吹き出しに文を出しません。
役割、記憶、設定を変えても、会話に使われるのは再起動の後です。`/setting` と `/apikey` はありません。
再現しているのは、音声認識、LLM、音声合成を順に使う CoreS3 用のビルド（`m5stack-cores3`）です。
公式の既定であるリアルタイム会話のビルドは、次の節を見てください。
`/config` の Wi-Fi のパスワードと API キーは、終了すると消えます。
設定ファイル (YAML) を壊す制御文字などを `/config` に送ると、実機は異常終了します。シミュレータも、何も保存せずに
再起動し、理由を端末と通信ログに出します。
実機は、設定ファイルのそろった SD カードを挿したままだと、`/config` で保存しても SD カードの設定で起動します。
シミュレータは、SD カードを抜いた実機と同じく、保存した設定で起動します。`/config/restart` の後は、実機の
起動と同じく約4秒、要求を待たせます（Wi-Fi をつなぐ時間は含みません）。実機の FTP サーバーはありません。

シミュレータは音声を作らないので、発話の長さは1文字 0.12 秒の見積もりです（AI_StackChan2 も同じ）。

会話中に、LLM は日時、音量、画面の明るさ、タイマー、長期記憶などの13のツールを呼べます。
タイマーで電源が切れると API は応答しなくなります。
ダッシュボードの「リセット」で起動し直します。

`/config` の首の中心（`center`）とずれ（`offset`）は、次の起動から首に効きます。正面になる中心の値は
公式の説明のとおりサーボの種類（`servo_type`）で違い、`PWM` は 90 と 90、`SCS` は 150 と 150、`M5_SCS` は
150 と 90 です。種類だけを変えると、実機と同じく首が大きく傾きます。スライダーの角度を正面とみなし、値が増えると
ロボットから見て右と下を向きます（向きは公式コードから推定したもので、実機では未確認です）。

画面は、会話、状態、音量の3ページです。ダッシュボードの「本体の画面」で、ページをめくる、音量を変える、
ウェイクワードを登録するなどの操作を試せます。ウェイクワードは声では聞き分けず、「ウェイクワードを話す」の
ボタンで話したことにします。QR コードは、代わりに本体の URL を文字で出します。首を動かすのは話している間と、
画面から話しかけた答えを考える間だけです。画面を押したときの「ピッ」という音と、アラームの音は、
ダッシュボードのページで鳴ります。

自作の MCP サーバーも試せます。設定のページか `/config` に、名前、ホスト名、ポートを登録して
再起動すると、実機と同じく `http://ホスト名:ポート/sse` につなぎ、そのツールを LLM に渡します。
対応するのは HTTP+SSE の形式だけです。サーバーが結果を送らずに切っても、実機は気づかず待ち続けます。
シミュレータは60秒（リアルタイム会話のビルドは実機と同じ30秒）で諦めます。

LLM は同じ環境変数で設定します。`STACKCHAN_LLM_MODEL` を省くと、実機と同じ `gpt-4o` になります。

### AI_StackChan_Ex のリアルタイム会話を使う

`--firmware ai-stackchan-ex-realtime` を付けると、公式の既定のビルド（`m5stack-cores3-realtime`）になります。
OpenAI の Live API と同じ形式の会話サーバーを、環境変数で指定します。

```powershell
$env:STACKCHAN_LIVE_URL = "ws://localhost:9000"   # /v1/live/sessions につなぎます
uv run python scripts/run_device_emulator.py --firmware ai-stackchan-ex-realtime
```

macOS と Linux では、1行目を `export STACKCHAN_LIVE_URL="ws://localhost:9000"` とします。

指定しなければどこにもつながず、吹き出しは「Connecting...」のままです。OpenAI のサーバーは有料なので、
シミュレータが自分からつなぐことはありません。`/config` で保存した API キーを、`Authorization` に付けて送ります。

- 「会話を始める・終える」で会話を始めます。60秒話さないと終わります。
- `/speech` は 503 を返し、`/chat` は何もしません（実機と同じ）。
- LLM が呼べるツールは、日時、音量、明るさ、表情、タイマー、長期記憶と、登録した MCP サーバーのものです。
- AI に Gemini を選ぶと、役割と記憶は使えますが、会話はできません（「Connecting...」のまま）。
- 首は、「首を動かす・止める」を押すまで正面のままです。
- 「会話サーバーとの会話」の「マイクの音を送る」と「声を鳴らす」で、ブラウザを使って話せます。
  マイクが切の間は、無音を送ります。実機と違い、本体の声が本体のマイクに入ることはありません。

### 自作アプリの自動テストで使う

画面のない環境（CI など）では `--no-browser` を付けて起動します。`--speed 10` を付けると、
首の動きと発話が最大10倍の速さで進みます。どの言語のテストからも、
ダッシュボード側のポートにある次の JSON で結果を確かめられます。

| URL | 内容 |
|---|---|
| `/healthz` | 起動の確認 |
| `/api/status.json` | 今の首の角度（度）、表情、吹き出し、発話中か、最後の発話、LED、リマインダー |
| `/api/traffic.json` | 通信ログ（アプリが送った内容と、返した応答） |

```sh
uv run python scripts/run_device_emulator.py --no-browser --port 8080 --speed 10
curl "http://127.0.0.1:8080/face?expression=1"
curl "http://127.0.0.1:8000/api/status.json"
```

Python のテストでは、起動も任せられます。手元に取得したこのリポジトリを、自作アプリの
開発用の依存に、pytest と一緒に加えてください（メッシュをリポジトリから読むため、`--editable` が必要です）。

```sh
uv add --dev pytest
uv add --dev --editable ../stackchan-simulator
```

pytest から `stackchan` フィクスチャが使えるようになります。テストごとに、空いている
ポートで新しい仮想スタックチャンが起動します。前のテストの設定は残りません。

```python
import httpx
import pytest


@pytest.fixture
def stackchan_options():  # 省略可。既定は report 構成、実際と同じ速さ、待機中の動きなし
    return {"profile": "m5stack", "speed": 10}


def test_greeting(stackchan):
    httpx.get(f"{stackchan.api_url}/speech", params={"say": "こんにちは"})
    assert stackchan.status().last_speech == "こんにちは"
    stackchan.wait_until(lambda status: not status.speaking)
    assert stackchan.traffic()[0]["title"] == "GET /speech?say=こんにちは"
```

pytest を使わない場合は、`with Emulator() as stackchan:`
（`from stackchan_sim.emulator import Emulator`）で同じものが使えます。MCP ツールの URL は
`stackchan.mcp_url` です。会話（`/chat` など）は、環境変数に LLM の設定があっても入力をそのまま返します。
応答を決めたいときは、`chat_backend` に関数を渡してください（`async def` でも使えます）。

```python
def answer(messages):  # {"role": ..., "content": ...} の一覧。最後が今の質問
    return "はい、" + messages[-1]["content"]

with Emulator(chat_backend=answer) as stackchan: ...
```

首の角度はシミュレータの向きで、製品版の yaw とは左右の符号が逆です（`pan_deg = -yaw`）。
使える引数の一覧は `help(Emulator)` で確認できます。

## 顔表示・音声・AI コンポーネント

- **顔は 3D ヘッドの本体モニターに表示**されます（組み立て後の実機のように一体表示。
  独立した顔パネルは廃止）。[m5stack-avatar](https://github.com/meganetaaan/m5stack-avatar)
  の既定の顔と同じ位置、大きさ、動きで 320×240 に描き、頭部前面のスクリーン面に
  貼っています。表情ごとの飾り（ハート、汗、怒りの印、縦の線、泡）も出ます。
  m5stack-avatar のソースコードや画像アセットは含みません。
- **視線モード**を GUI で切替できます（追従＝pan/tilt 連動／サッケード＝本家風ランダム
  ／両立）。
- **音声対話**: 「音声を再生」で発話テキストをブラウザ読み上げ（口パク連動）、
  「マイクで話す」で音声認識→応答までを実行（対応ブラウザ・ユーザ操作が必要）。
- **AI はコンポーネント化**され差し替え容易です（`web/ai/`）。LLM は OpenAI 互換
  （環境変数で設定）、TTS/STT は既定でブラウザ実装、サーバ側アダプタも追加可能。

> **LLM 連携に関する注意:** 本プロジェクトは任意の OpenAI 互換 LLM エンドポイントに
> 接続できます。各 LLM サービスの利用規約・料金・データ保持ポリシーは利用者ご自身で
> 確認してください。API キーは環境変数で渡し、リポジトリに含めないでください。
> `/apikey_set` で保存した値や `/chat` の会話内容は、終了するまでメモリ上に保持されます
> （暗号化されません）。役割はファイルに残ります。会話内容の取り扱いにご注意ください。

## ディレクトリ構成

| パス | 役割 |
|---|---|
| `src/stackchan_sim/params.py` | 物理パラメータ（唯一の真実の源。レポート由来） |
| `src/stackchan_sim/model.py` | `params` から MJCF を生成 |
| `src/stackchan_sim/robot.py` | MuJoCo モデルのラッパー `StackchanRobot` |
| `src/stackchan_sim/controller.py` | サーボモデル（速度レート制限＋トルククランプ）、PD ゲイン |
| `src/stackchan_sim/ik.py` | 2 自由度 注視 逆運動学（解析解） |
| `src/stackchan_sim/idle.py` | 待機中の首の動き（AI_StackChan2 の動作を参考） |
| `src/stackchan_sim/web/m5stack_agent.py` | M5Stack 製品版の会話サーバーへの接続（本体側） |
| `src/stackchan_sim/web/m5stack_activation.py` | 会話サーバーの接続先を設定サーバーに聞く手順（本体側） |
| `src/stackchan_sim/web/m5stack_main.py` | M5Stack 製品版の、仕事を順番に処理する部分 |
| `src/stackchan_sim/web/m5stack_lan.py` | 製品版の遠隔操作で、アプリと直接つなぐ接続 |
| `src/stackchan_sim/web/m5stack_pictures.py` | 製品版の MCP ツールのうち、画像を送る、表示するもの |
| `src/stackchan_sim/web/m5stack_camera.py` | カメラの映像の代わりに送る画像 |
| `src/stackchan_sim/web/m5stack_control.py` | 製品版の顔、首、LED を動かす JSON の命令 |
| `src/stackchan_sim/web/m5stack_radio.py` | 製品版の無線のアプリ（ESP-NOW、BLE） |
| `src/stackchan_sim/web/m5stack_setup.py` / `m5stack_wifi.py` | 製品版の Wi-Fi の設定と、周りの Wi-Fi |
| `src/stackchan_sim/web/m5stack_mcp.py` | M5Stack 製品版の MCP ツール（HTTP で提供） |
| `src/stackchan_sim/web/m5stack_remote.py` | M5Stack 製品版の遠隔操作（本体側の接続） |
| `src/stackchan_sim/web/ai_stackchan_screen.py` | AI_StackChan2 の画面の操作（独り言、電池残量など） |
| `src/stackchan_sim/web/device_memory.py` | 再起動後も残る設定（音量、声、役割、名前） |
| `src/stackchan_sim/web/traffic.py` | 外部のアプリとの通信ログ |
| `src/stackchan_sim/web/m5stack_relay.py` | 遠隔操作を手元で試すための中継サーバー |
| `src/stackchan_sim/m5stack_avatar.py` | M5Stack 製品版の顔の状態（表情、瞬き、口の動き） |
| `src/stackchan_sim/m5stack_idle.py` | M5Stack 製品版の待機中の首の動き |
| `src/stackchan_sim/m5stack_reactions.py` | M5Stack 製品版の反応（頭のタッチ、振る動作） |
| `src/stackchan_sim/m5stack_motion.py` | M5Stack 製品版の首の動き（公式ファームウェアの動作を参考） |
| `src/stackchan_sim/m5stack_animation.py` | 上の動きと LED の色の、時間による変わり方 |
| `src/stackchan_sim/emulator.py` | 仮想スタックチャンを Python から起動・確認する部品 |
| `src/stackchan_sim/pytest_plugin.py` | 自作アプリのテスト用の pytest フィクスチャ |
| `src/stackchan_sim/sim.py` | ヘッドレス実行＋インタラクティブビューア補助 |
| `src/stackchan_sim/web/server.py` | Web ダッシュボード用 FastAPI バックエンド＋WebSocket |
| `src/stackchan_sim/web/simloop.py` | 非同期シミュレーションループ、録画・再生 |
| `src/stackchan_sim/web/contract.py` | API／WS の共通契約（唯一の真実の源） |
| `src/stackchan_sim/web/compat.py` | AI_StackChan2 互換 HTTP API |
| `src/stackchan_sim/web/ai_stackchan_ex/` | AI_StackChan_Ex 互換 HTTP API |
| `src/stackchan_sim/web/listening.py` | ポートを開いてサーバーを動かす部品 |
| `src/stackchan_sim/web/device_http.py` | 上の2つに共通の、実機の Web サーバー |
| `src/stackchan_sim/web/conversation.py` | 会話の流れ（履歴・考え中・失敗時の応答） |
| `src/stackchan_sim/web/ai/` | 差し替え可能な AI コンポーネント（LLM/TTS/STT 抽象） |
| `src/stackchan_sim/web/llm.py` | `web/ai` への薄いファサード（後方互換） |
| `src/stackchan_sim/web/static/js/face_renderer.js` | 本家準拠の顔描画（320×240、本体モニターに貼付） |
| `src/stackchan_sim/web/static/js/i18n.js` | 画面の言語の切り替えと、英語の対訳 |
| `src/stackchan_sim/web/static/js/audio.js` | ブラウザ音声 I/O（TTS / 音声認識） |
| `scripts/run_device_emulator.py` | 実機互換モード起動（ダッシュボード＋互換API） |
| `src/stackchan_sim/web/static/` | three.js フロントエンド（同梱、実行時 CDN なし） |
| `scripts/run_web_dashboard.py` | Web ダッシュボードの起動スクリプト |
| `evaluation/` | 公式のコードや資料と動きを照らし合わせる検査と、その記録 |
| `models/stackchan/stackchan.xml` | デフォルト MJCF のスナップショット（`model.write_model` で再生成） |
| `models/stackchan/meshes/` | STL メッシュ |
| `artifacts/` | 生成物・実行時出力の集約先（git 管理対象外。デモ png / playwright 出力など） |

## ライセンス

本プロジェクトのソースコード・モデル・ドキュメントは **Apache License 2.0** の
下で公開します（[`LICENSE`](LICENSE)）。

- 一部のモデルスケルトンおよび STL メッシュは **rostack-chan** 由来で、
  Apache-2.0 の条件に従って再配布しています（改変あり）。詳細は
  [`NOTICE`](NOTICE)、[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)、
  [`models/stackchan/NOTICE`](models/stackchan/NOTICE) を参照してください。
- 足のメッシュ（`feet_SCS0009.stl`）は、本家 [stack-chan](https://github.com/stack-chan/stack-chan)
  （Copyright 2021 Shinya Ishikawa、Apache-2.0）のファイルと同じものです。
- M5Stack 製品版の MCP ツール（`self.robot`）の説明文、顔や首の動きに使う値、遠隔操作の通信形式は、
  [公式ファームウェア](https://github.com/m5stack/StackChan)（MIT）によります。
- 製品版と CoreS3 の STL（`StackChan-*.stl`、`CoreS3-Frame.stl`）は、
  [M5_Hardware](https://github.com/m5stack/M5_Hardware)（Copyright (c) 2021 M5Stack、MIT）
  によります。`CoreS3-Frame.stl` は、元のファイルから外枠だけを取り出したものです。
- three.js（MIT, three.js authors）を `web/static/vendor/` に同梱しています。
- 本プロジェクトは **非公式** の Stack-chan シミュレータであり、Stack-chan 本体
  プロジェクトおよび各権利者とは別個に開発されています。
- 「スタックチャン」および「stack-chan」は、ししかわ（石川真也）氏の登録商標です。
  その他の製品名は各社の商標または登録商標です。
- AI_StackChan2 互換 API および本家風の顔描画は、公開実装・概念を参考にした**独自実装**で、
  それらのソースコードやアセットは含みません。

## クレジット

- スタックチャン（[stack-chan/stack-chan](https://github.com/stack-chan/stack-chan)）:
  作者 ししかわ（石川真也）氏。
- 運動学スケルトン（リンク変換、関節軸）と STL メッシュ
  （`feet_SCS0009.stl`、`bracket_SCS0009_marged.stl`、`stackchan_shell.stl`）:
  Ar-Ray-code 氏による [**rostack-chan**](https://github.com/Ar-Ray-code/rostack-chan)
  （Apache-2.0）。
- AI_StackChan_Ex（[ronron-gh](https://github.com/ronron-gh/AI_StackChan_Ex)） — 互換 API の参考
- AI_StackChan2（[robo8080](https://github.com/robo8080/AI_StackChan2)） — 互換
  API の挙動参考。
- m5stack-avatar（[meganetaaan](https://github.com/meganetaaan/m5stack-avatar)） —
  顔の位置、大きさ、動きの参考。
