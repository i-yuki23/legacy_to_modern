provider "google" {
  project = var.project_id
  region  = var.region
}

# 1. Service Account
resource "google_service_account" "middleware_sa" {
  account_id   = "legacy-middleware-sa"
  display_name = "Service Account for Legacy Middleware"
}

# 2. Google Cloud Storage (GCS)
resource "google_storage_bucket" "ingestion_bucket" {
  name          = var.bucket_name
  location      = var.region
  force_destroy = true # Convenient for cleanup, use with caution in prod

  uniform_bucket_level_access = true
}

# GCS Notification
resource "google_storage_notification" "bucket_notification" {
  bucket             = google_storage_bucket.ingestion_bucket.name
  payload_format     = "JSON_API_V1"
  topic              = google_pubsub_topic.file_updates.id
  event_types        = ["OBJECT_FINALIZE"]
  object_name_prefix = "input/"

  depends_on = [google_pubsub_topic_iam_binding.binding]
}

# 3. Pub/Sub
resource "google_pubsub_topic" "file_updates" {
  name = "file-upload-notifications"
}

resource "google_pubsub_subscription" "middleware_subscription" {
  name  = "middleware-subscription"
  topic = google_pubsub_topic.file_updates.name
}

# Grant GCS permission to publish to Pub/Sub
data "google_storage_project_service_account" "gcs_account" {
}

resource "google_pubsub_topic_iam_binding" "binding" {
  topic   = google_pubsub_topic.file_updates.id
  role    = "roles/pubsub.publisher"
  members = ["serviceAccount:${data.google_storage_project_service_account.gcs_account.email_address}"]
}

# 4. BigQuery
resource "google_bigquery_dataset" "mlops_logs" {
  dataset_id  = "mlops_logs"
  description = "Dataset for MLOps logs"
  location    = var.region
}

resource "google_bigquery_table" "prediction_logs" {
  dataset_id = google_bigquery_dataset.mlops_logs.dataset_id
  table_id   = "prediction_logs"

  time_partitioning {
    type  = "DAY"
    field = "timestamp"
  }

  schema = <<EOF
[
  {
    "name": "request_id",
    "type": "STRING",
    "mode": "REQUIRED"
  },
  {
    "name": "timestamp",
    "type": "TIMESTAMP",
    "mode": "REQUIRED"
  },
  {
    "name": "input_temperature",
    "type": "FLOAT",
    "mode": "NULLABLE"
  },
  {
    "name": "input_vibration",
    "type": "INTEGER",
    "mode": "NULLABLE"
  },
  {
    "name": "anomaly_score",
    "type": "FLOAT",
    "mode": "NULLABLE"
  },
  {
    "name": "model_version",
    "type": "STRING",
    "mode": "NULLABLE"
  },
  {
    "name": "source_file",
    "type": "STRING",
    "mode": "NULLABLE"
  }
]
EOF
}

# 5. IAM (Permissions)
# GCS Object Admin (ファイルの読み書き移動)
resource "google_project_iam_member" "sa_storage_admin" {
  project = var.project_id
  role    = "roles/storage.objectAdmin"
  member  = "serviceAccount:${google_service_account.middleware_sa.email}"
}

# Pub/Sub Subscriber (メッセージの受信)
resource "google_project_iam_member" "sa_pubsub_subscriber" {
  project = var.project_id
  role    = "roles/pubsub.subscriber"
  member  = "serviceAccount:${google_service_account.middleware_sa.email}"
}

# BigQuery Data Editor (ログの書き込み)
resource "google_project_iam_member" "sa_bigquery_editor" {
  project = var.project_id
  role    = "roles/bigquery.dataEditor"
  member  = "serviceAccount:${google_service_account.middleware_sa.email}"
}

# Vertex AI User (予測APIの呼び出し)
resource "google_project_iam_member" "sa_vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.middleware_sa.email}"
}

# 6. Artifact Registry
resource "google_artifact_registry_repository" "mlops_repo" {
  location      = var.region
  repository_id = "mlops-repo"
  description   = "Docker repository for MLOps pipeline"
  format        = "DOCKER"
}

# 7. Vertex AI Endpoint
resource "google_vertex_ai_endpoint" "anomaly_detection_endpoint" {
  name        = "anomaly-detection-endpoint"
  location    = var.region
  description = "Endpoint for anomaly detection model"
  display_name = "anomaly-detection-endpoint"
}

