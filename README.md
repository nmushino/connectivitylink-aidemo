# AI Gateway Demo — 難易度ルーティング

Chat UI → **Connectivity Link (Kuadrant) Gateway** → **難易度ルーター** → フロンティアAI(Haiku / Sonnet / Opus から選択)/ オープンLLM (Qwen)

```
Browser ─▶ Gateway(Istio) ──AuthPolicy(APIキー→tier)
                           ──TokenRateLimitPolicy(tier別トークン予算)
                           ─▶ difficulty-router ─ 簡単 ─▶ Qwen (vLLM)      安い
                                                └ 難しい ─▶ フロンティアAI   高い
```

役割分担: **Gateway = 認証・トークン予算・観測**、**ルーター = プロンプト難易度でモデル選択**。
ルーターは判定結果を `x-routed-tier` / `x-routed-model` / `x-difficulty-score` ヘッダと
レスポンスの `x_router` に載せます(UIの判定理由・コスト表示に使用)。

## ローカルで動かす(キー・GPU不要)

```bash
python3 -m venv .venv && .venv/bin/pip install -r router/requirements.txt
cd router && ../.venv/bin/uvicorn app:app --port 8099
# http://localhost:8099 を開く
```

バックエンド URL が未設定の側は **MOCK** になります(UI右下に表示)。実モデルにつなぐには:

```bash
export OPEN_BASE_URL=http://localhost:11434/v1   # Ollama / vLLM など OpenAI互換
export OPEN_MODEL=qwen3
# フロンティア: WIF(ANTHROPIC_FEDERATION_RULE_ID / ANTHROPIC_ORGANIZATION_ID / ANTHROPIC_IDENTITY_TOKEN_FILE)
# または FRONTIER_BASE_URL=https://api.anthropic.com + FRONTIER_API_KEY=...(OpenAI互換URLでも可)
```

その他: `DIFFICULTY_THRESHOLD`(既定40)、`*_PRICE_IN/OUT`(USD/100万トークン)。フロンティアの既定は Claude Sonnet 5.5 の公式単価(入力 $2 / 出力 $10)、オープンモデルは自前運用の想定値($0.2 / $0.6)です。

## 難易度の判定

[router/classifier.py](router/classifier.py) のヒューリスティック(コード、設計、数学、多段階推論、長さ、
複数の依頼で加点。あいさつ・翻訳・用語説明で減点)。`classify()` を LLM/埋め込み判定に差し替えれば高度化できます。
バックエンド失敗時は反対側へ自動フォールバックします。

## OpenShift へデプロイ

Qwen はクラスタ内の Ollama(CPU、既定 `qwen3:1.7b`)、フロンティアは Claude Sonnet(`claude-sonnet-5-5`)です。

```bash
oc login ...                      # 対象クラスタにログイン済みであること
./deploy/install.sh               # 対象クラスタを表示し、y で続行 (ASSUME_YES=1 で省略)
```

- ルーターのイメージはクラスタ内でビルドします(`k8s/build.yaml`)
- Qwen は初回起動時にモデルをインターネットから取得します(出口通信が必要)。進捗は `oc logs -f deploy/qwen`
- ホスト名は既定で `ai-gateway.<クラスタのドメイン>`(`HOST=` で変更)
- `SKIP_POLICIES=1` で AuthPolicy / TokenRateLimitPolicy を後回しにできます
- デモ用 API キーは `deploy/demo-keys.sh` が乱数で作ります(無ければ作成、`--rotate` で入れ替え)。値は `./.demo-keys`(権限600・git管理外)にだけ保存されます。APIクライアント用で、チャットUIでは入力不要です

### Claude への認証

**いちばん簡単: Claude Console で作った API キーを入れる**

```bash
KUBECONFIG=... ./deploy/set-frontier-key.sh   # キーは非表示で入力。画面・履歴・ファイルに残らない
```

ルーターは `https://api.anthropic.com/v1/messages` を `x-api-key` で呼びます(モデルは `claude-sonnet-5-5`)。
キーが無ければ MOCK です。キーは Secret `llm-backends` に入ります。

**キーをクラスタに置きたくない場合: Workload Identity Federation(任意)**

Pod の ServiceAccount トークンを短命のアクセストークンに交換します。Console で発行者(`https://kubernetes.default.svc`、
JWKS は `oc get --raw /openid/v1/jwks` の `keys` を手動貼り付け)とルール(`system:serviceaccount:ai-gateway-demo:difficulty-router`、
audience `https://api.anthropic.com`)を作り、`./deploy/set-wif.sh` に ID を渡します。
([Claude docs](https://platform.claude.com/docs/en/manage-claude/wif-providers/kubernetes)、実装は [router/anthropic_wif.py](router/anthropic_wif.py))

## 入口と制限(Gateway)

| 入口 | パス | 認証 | トークン予算 |
|---|---|---|---|
| チャットUI | `/ui-api/` | 匿名(`ui-auth`) | **全員共有の安全上限** 200,000 トークン/時間(超過で 429。open も止まる) |
| APIクライアント | `/v1/` | APIキー(`llm-auth`、`./.demo-keys`) | キー別: free 5,000 / pro 100,000 tok/時間 |

- UI は APIキー入力が不要です。代わりに上限をかけています。**URLを知る人は誰でも、この予算の範囲でClaudeを呼べます**(公開デモなら予算を小さく保ってください)
- `AuthPolicy` の `response.success.filters.identity` で `userid` / `tier` を公開しないと、`TokenRateLimitPolicy` は `auth.identity.*` を読めず**何も数えません**(wasm-shim が `NoSuchKey("identity")`)
- カウンター式に引用符を入れると Limitador の制限ファイルが壊れ、**共有 Limitador の再読み込みが全体で止まります**(`annotations["x"]` 形式は使わない)
- OpenShift Route のタイムアウトは 300s(既定30sだと CPU の Qwen 応答で 504)

## Claude の予算と open へのフォールバック

Gateway の 429 は、リクエストがルーターに届く**前**に返ります。さらにトークン予算は open(Qwen)の分も数えるので、
Gateway の予算だけだと「予算切れ → open で答える」ができません。そこで二段構えにしています。

| 層 | 何を数える | 超過したとき |
|---|---|---|
| ルーター `FRONTIER_BUDGET_TOKENS`(既定 20,000 / `FRONTIER_BUDGET_WINDOW` 3,600秒、全員共有) | **Claude の分だけ** | 難しい質問も **open にフォールバック**(回答に「予算超過 → open」と表示)。`0` で無制限 |
| Gateway の安全上限(UI は 200,000 トークン/時間) | open も含む全部 | 429(全リクエスト停止) |

ルーターの集計はメモリ上です(再起動で消える、レプリカごと)。画面右の「Claudeの予算」で残量を確認できます。

## フロンティアモデルの選択

UI のドロップダウン、または API ヘッダ `x-frontier-model: haiku|sonnet|opus`(省略・不明値は `sonnet`)。
難しい質問の送り先だけが変わります。単価は公式料金(USD/100万トークン、2026-12-07 確認):
Haiku 5.5 $0.10/$0.50(100kトークン以下のプロンプト)、Sonnet 5.5 $2/$10、Opus 5.5 $4/$20。

## 制約

- 非ストリーミングのみ(`stream` は無視)。トークン数が確定してから Gateway が加算するため、予算は1リクエスト分超過しうる
- 統計はルーター1プロセスのメモリ内(再起動で消える。複数レプリカでは合算されない)
- tier別トークン予算は1つのルートに掛かるため、frontier/open 別の予算にはなりません(分けたい場合はルーターを2ルートに分ける)

## テスト

```bash
.venv/bin/pip install pytest && .venv/bin/python -m pytest tests
```
