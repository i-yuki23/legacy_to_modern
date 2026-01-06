# Legacy-to-Modern Integration: GCS File Watching System

## 導入：実案件での活用イメージ

最新の AI や機械学習を導入したくても、レガシーシステム側が API 連携に対応しておらず「ファイル交換しか道がない」という場面を何度も見てきました。
この構成はそうした現場で実際に採用しているパターンを、そのまま再現したものです。

- **工場のセンサーデータ管理**  
  数十年前の制御システムが 1 時間おきに CSV/XML を共有フォルダへ書き出す仕様。改修が難しいため、外部とはファイル連携のみ。
- **金融・基幹システムのバッチ処理**  
  外部 API を叩く機能がなく、データ連携は今も FTP/ファイル転送が前提。安全側に倒すと「ファイルを置く」以外の選択肢がない。
- **オンプレからクラウドへの橋渡し**  
  社内からの外向き HTTP は禁止されているが、GCS Connector などでクラウドストレージに同期することは許可されている。

こうした制約下でも、以下のような価値を担保できます。

- **疎結合な連携**: レガシー側は「決められた場所にファイルを置く」だけで完結するため、現場システムの改修コストを最小限に抑えられます。
- **イベント駆動でのコスト最適化**: ファイル到着時にだけ Cloud Run が起動して処理するため、常時サーバーを立てる必要がありません。
- **Pub/Sub による信頼性**: 推論エラーや一時的な負荷増大に遭遇してもメッセージが保持され、確実に再処理できます。
- **BigQuery への自動蓄積**: 推論結果を即座に BigQuery に流し込むことで、ダッシュボード化や再学習のためのデータ収集が自動的に進みます。

以下では、この仕組みをどのように構築しているかを具体的に説明します。GCS へアップロードされた XML を Cloud Run 上の Middleware が Pub/Sub Pull で受信し、Vertex AI Endpoint へスコアリングを投げ、結果と履歴を BigQuery へ蓄積します。

## アーキテクチャ

```
┌─────────────────┐
│ Legacy System   │  XMLファイル (legacy_client.py)
└────────┬────────┘
         │ ① Upload XML to gs://bucket/input/
         ▼
┌─────────────────────────┐
│ Google Cloud Storage    │
└────────┬────────────────┘
         │ ② Notification (OBJECT_FINALIZE, prefix input/)
         ▼
┌─────────────────────────┐
│ Cloud Pub/Sub           │
└────────┬────────────────┘
         │ ③ Pull Subscription
         ▼
┌─────────────────────────┐
│ Cloud Run (Middleware)  │  FastAPI + Pub/Sub subscriber
│  - XMLパース/クリーニング   │
│  - Vertex Endpoint呼び出し │
│  - BigQuery ログ書き込み   │
│  - GCSファイル移動         │
└────────┬────────────────┘
         │ ④ Prediction
         ▼
┌─────────────────────────┐
│ Vertex AI Endpoint      │  FastAPIコンテナを Vertex に登録
└─────────────────────────┘
```

## GCS バケット構造

```
gs://mlops-input-data-modern_to_legacy/
├── input/      ← レガシーシステムがアップロード
├── processed/  ← 処理成功したファイル
└── error/      ← 解析や推論が失敗したファイル
```

## セットアップ

### 1. 前提条件

- GCP プロジェクト作成済み (`PROJECT_ID`)
- gcloud / gsutil / Cloud SDK インストール済み
- Artifact Registry, Cloud Run, Vertex AI, Pub/Sub, BigQuery API を有効化
- Python 3.11 / Docker がローカルに存在（開発・クライアント実行用）

### 2. GCS と Pub/Sub

```bash
export PROJECT_ID=dsg-sandbox
export BUCKET_NAME=mlops-input-data-modern_to_legacy
export TOPIC_NAME=file-upload-notifications
export SUBSCRIPTION_NAME=middleware-subscription

gsutil mb -p $PROJECT_ID -l asia-northeast1 gs://$BUCKET_NAME

gcloud pubsub topics create $TOPIC_NAME --project=$PROJECT_ID

gcloud pubsub subscriptions create $SUBSCRIPTION_NAME \
  --topic=$TOPIC_NAME \
  --project=$PROJECT_ID

# GCS Notification（input/ プレフィックスのみ）
gsutil notification create \
  -t $TOPIC_NAME \
  -f json \
  -e OBJECT_FINALIZE \
  -p input/ \
  gs://$BUCKET_NAME
```

### 3. BigQuery

```bash
export BQ_DATASET=mlops_logs
export BQ_TABLE=prediction_logs

bq --project_id=$PROJECT_ID mk --data_location=asia-northeast1 $BQ_DATASET
bq --project_id=$PROJECT_ID mk \
  --schema request_id:STRING,timestamp:TIMESTAMP,input_temperature:FLOAT,input_vibration:INTEGER,anomaly_score:FLOAT,model_version:STRING,source_file:STRING \
  $BQ_DATASET.$BQ_TABLE
```

### 4. サービスアカウント

```bash
export SERVICE_ACCOUNT=legacy-middleware-sa

gcloud iam service-accounts create $SERVICE_ACCOUNT \
  --display-name="Legacy Middleware Service Account" \
  --project=$PROJECT_ID

gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member="serviceAccount:$SERVICE_ACCOUNT@$PROJECT_ID.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"

gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member="serviceAccount:$SERVICE_ACCOUNT@$PROJECT_ID.iam.gserviceaccount.com" \
  --role="roles/pubsub.subscriber"

gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member="serviceAccount:$SERVICE_ACCOUNT@$PROJECT_ID.iam.gserviceaccount.com" \
  --role="roles/bigquery.dataEditor"

gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member="serviceAccount:$SERVICE_ACCOUNT@$PROJECT_ID.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

(ローカルで `legacy_client.py` を動かす場合のみ `gcloud iam service-accounts keys create key.json ...` で JSON キーを作成し、`.gitignore` 済みの `key.json` を使います。)

### 5. Vertex AI Prediction API のデプロイ

1. Artifact Registry に API 用イメージを登録
   ```bash
   export REGION=asia-northeast1
   export REPO_NAME=mlops-repo
   export API_IMAGE=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO_NAME/vertex-api:$(date +%Y%m%d-%H%M%S)

   gcloud artifacts repositories create $REPO_NAME \
     --repository-format=docker \
     --location=$REGION --description="Legacy Vertex API images"
   gcloud builds submit api --tag $API_IMAGE
   ```
2. Vertex Endpoint に登録 (`infra/deploy_vertex_endpoint.py` を使用)
   ```bash
   python infra/deploy_vertex_endpoint.py \
     --project $PROJECT_ID \
     --region $REGION \
     --image-uri $API_IMAGE \
     --model-display-name vertex-api-model \
     --endpoint-display-name vertex-api-endpoint \
     --deployed-model-display-name vertex-api-instance \
     --env MODEL_VERSION=v1.0.0
   ```
   出力される Endpoint ID を `VERTEX_AI_ENDPOINT_ID` として控えておきます。

### 6. Middleware を Cloud Run へデプロイ

```bash
export MIDDLEWARE_IMAGE=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO_NAME/legacy-middleware:$(date +%Y%m%d-%H%M%S)

gcloud builds submit middleware --tag $MIDDLEWARE_IMAGE

gcloud run deploy legacy-middleware \
  --image=$MIDDLEWARE_IMAGE \
  --region=$REGION \
  --platform=managed \
  --execution-environment=gen2 \
  --service-account=$SERVICE_ACCOUNT@$PROJECT_ID.iam.gserviceaccount.com \
  --port=8001 \
  --min-instances=1 \
  --max-instances=3 \
  --timeout=3600 \
  --set-env-vars="GCP_PROJECT_ID=$PROJECT_ID,GCS_BUCKET_NAME=$BUCKET_NAME,PUBSUB_SUBSCRIPTION_NAME=$SUBSCRIPTION_NAME,VERTEX_AI_ENDPOINT_ID=<ENDPOINT_ID>,VERTEX_AI_REGION=$REGION,BQ_DATASET=$BQ_DATASET,BQ_TABLE=$BQ_TABLE,MODEL_VERSION=v1.0.0" \
  --no-allow-unauthenticated
```

環境変数は Cloud Run で一括管理します。ローカル開発向けには `middleware/.env.example` をコピーして `.env` を作成します。

### 7. Legacy クライアントでエンドツーエンド検証

```bash
export GCS_BUCKET_NAME=$BUCKET_NAME
export GOOGLE_APPLICATION_CREDENTIALS=./key.json  # ローカルのみ
python legacy_client.py
```

アップロード直後に `gcloud pubsub subscriptions pull middleware-subscription --limit=5 --auto-ack --project=$PROJECT_ID` でメッセージを確認し、Cloud Run ログには `processing_started` → `prediction_successful` → `bigquery_insert_success` が出るはずです。

## ローカル開発（任意）

FastAPI サービス同士をローカルで動かしたい場合は `.env` を作成して `docker-compose up --build` を実行します。この構成では middleware が HTTP 経由 (`VERTEX_AI_URL`) で `api` コンテナを呼びます。Vertex Endpoint ではなく Cloud Run API を使った検証時に便利です。

## 運用確認

- Middleware ヘルスチェック: `gcloud run services proxy legacy-middleware --region=$REGION & curl http://localhost:8080/health`
- Vertex Endpoint テスト:
  ```bash
  gcloud ai endpoints predict <ENDPOINT_ID> \
    --region=$REGION \
    --json-request '{"instances":[{"temperature":25,"vibration":60}]}'
  ```
- BigQuery ドリフト集計:
  ```bash
  bq query --use_legacy_sql=false \
    'SELECT DATE(timestamp) AS dt,
            AVG(anomaly_score) AS avg_score,
            COUNT(*) AS samples
       FROM `mlops_logs.prediction_logs`
      GROUP BY dt
      ORDER BY dt DESC'
  ```

## トラブルシューティング

| 症状 | 原因/対処 |
| --- | --- |
| Vertex 呼び出しで `missing temperature` | Vertex Endpoint は `{"instances":[...]}` 形式を要求します。`api/main.py` は対応済みだが、古いコンテナを Vertex に載せているとエラーになります。最新イメージを再アップロード。 |

## プロジェクト構成

```
.
├── api/                        # Vertex AI Prediction API (FastAPI)
├── middleware/                 # Cloud Run Middleware (FastAPI + Pub/Sub)
├── infra/deploy_vertex_endpoint.py  # Vertex モデル/エンドポイント登録スクリプト
├── docker-compose.yml          # ローカル検証用
├── legacy_client.py            # レガシーシステムシミュレータ
├── README.md
└── その他設定ファイル (.env.example, pyproject.toml など)
```

## 学習ポイント

1. **ファイルベース統合**: API を持てないレガシー環境との連携。
2. **GCP サービス連携**: Cloud Storage / Pub/Sub / Cloud Run / Vertex AI / BigQuery を組み合わせたイベント駆動処理。
3. **MLOps モニタリング**: BigQuery に推論ログを貯め、ドリフト検知や再学習トリガーに利用。

## ライセンス

MIT License
