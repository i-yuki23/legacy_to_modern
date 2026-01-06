#!/usr/bin/env python3
"""Deploy the FastAPI-based prediction service to Vertex AI as a custom endpoint."""

from __future__ import annotations

import argparse
from typing import Dict

from google.cloud import aiplatform


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Deploy the Vertex API container to Vertex AI Endpoint."
    )
    parser.add_argument("--project", required=True, help="GCP project ID.")
    parser.add_argument("--region", required=True, help="Vertex AI region (e.g. asia-northeast1).")
    parser.add_argument(
        "--image-uri",
        required=True,
        help="Artifact Registry image URI for the API container.",
    )
    parser.add_argument(
        "--model-display-name",
        default="vertex-api-model",
        help="Display name for the uploaded Vertex AI model.",
    )
    parser.add_argument(
        "--endpoint-display-name",
        default="vertex-api-endpoint",
        help="Display name for the Vertex AI endpoint.",
    )
    parser.add_argument(
        "--deployed-model-display-name",
        default="vertex-api-instance",
        help="Display name for the deployed model on the endpoint.",
    )
    parser.add_argument(
        "--machine-type",
        default="n1-standard-2",
        help="Machine type for the endpoint deployment.",
    )
    parser.add_argument(
        "--min-replica-count",
        type=int,
        default=1,
        help="Minimum number of endpoint replicas.",
    )
    parser.add_argument(
        "--max-replica-count",
        type=int,
        default=1,
        help="Maximum number of endpoint replicas.",
    )
    parser.add_argument(
        "--env",
        nargs="*",
        default=[],
        help="Environment variables for the container, expressed as KEY=VALUE.",
    )
    return parser.parse_args()


def parse_env(env_list: list[str]) -> Dict[str, str]:
    env_dict: Dict[str, str] = {}
    for entry in env_list:
        if "=" not in entry:
            raise ValueError(f"Invalid env entry '{entry}'. Expected KEY=VALUE.")
        key, value = entry.split("=", 1)
        env_dict[key] = value
    return env_dict


def main() -> None:
    args = parse_args()
    environment = parse_env(args.env)

    aiplatform.init(project=args.project, location=args.region)

    print("Uploading model to Vertex AI...")
    model = aiplatform.Model.upload(
        display_name=args.model_display_name,
        serving_container_image_uri=args.image_uri,
        serving_container_predict_route="/predict",
        serving_container_health_route="/health",
        serving_container_ports=[8000],
        serving_container_environment_variables=environment or None,
    )

    print("Creating Vertex AI endpoint (or reusing if exists)...")
    endpoint = aiplatform.Endpoint.create(display_name=args.endpoint_display_name)

    print("Deploying model to endpoint...")
    model.deploy(
        endpoint=endpoint,
        deployed_model_display_name=args.deployed_model_display_name,
        traffic_split={"0": 100},
        machine_type=args.machine_type,
        min_replica_count=args.min_replica_count,
        max_replica_count=args.max_replica_count,
    )

    print("Deployment complete.")
    print(f"Model resource: {model.resource_name}")
    print(f"Endpoint resource: {endpoint.resource_name}")


if __name__ == "__main__":
    main()
