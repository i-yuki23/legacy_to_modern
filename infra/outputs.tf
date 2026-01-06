output "service_account_email" {
  description = "The email of the created service account"
  value       = google_service_account.middleware_sa.email
}

output "bucket_name" {
  description = "The name of the created GCS bucket"
  value       = google_storage_bucket.ingestion_bucket.name
}

output "subscription_name" {
  description = "The name of the created Pub/Sub subscription"
  value       = google_pubsub_subscription.middleware_subscription.name
}

output "artifact_registry_repo_url" {
  description = "The URL of the Artifact Registry Docker repository"
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.mlops_repo.name}"
}

output "vertex_ai_endpoint_name" {
  description = "The name of the created Vertex AI Endpoint"
  value       = google_vertex_ai_endpoint.anomaly_detection_endpoint.name
}
