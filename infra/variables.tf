variable "project_id" {
  description = "The ID of the GCP project"
  type        = string
}

variable "region" {
  description = "The GCP region to deploy resources to"
  type        = string
  default     = "asia-northeast1"
}

variable "bucket_name" {
  description = "The name of the GCS bucket for file ingestion"
  type        = string
}
