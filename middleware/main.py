#!/usr/bin/env python3
"""
Legacy-to-Modern Middleware (GCS File Watcher)

This middleware:
1. Subscribes to Pub/Sub topic for GCS file notifications
2. Downloads XML files from GCS input/ folder
3. Parses and cleans legacy XML data
4. Calls Vertex AI prediction API
5. Moves files to processed/ (success) or error/ (failure)

This is the most common pattern in banks and manufacturing:
"We can't give you API access, but we can drop files in a folder"
"""

import asyncio
import json
import os
import re
import threading
import uuid
from datetime import datetime

import httpx
import structlog
import uvicorn
from fastapi import FastAPI
from google.cloud import bigquery, pubsub_v1, storage
from google.cloud.aiplatform_v1 import PredictionServiceClient
from google.protobuf import json_format, struct_pb2
from lxml import etree

# Configure structlog for JSON output (Production-Ready Logging)
structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),  # JSON output for log aggregation
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# FastAPI app (only for health check)
app = FastAPI(title="Legacy Middleware (GCS File Watcher)", version="2.0.0")

# Environment variables
GCP_PROJECT_ID = os.getenv("GCP_PROJECT_ID", "dsg-sandbox")
GCS_BUCKET_NAME = os.getenv("GCS_BUCKET_NAME", "mlops-input-data-modern-to-legacy")
PUBSUB_SUBSCRIPTION_NAME = os.getenv(
    "PUBSUB_SUBSCRIPTION_NAME", "middleware-subscription"
)
VERTEX_AI_URL = os.getenv("VERTEX_AI_URL", "http://api:8000/predict")
VERTEX_AI_ENDPOINT_ID = os.getenv("VERTEX_AI_ENDPOINT_ID")
VERTEX_AI_REGION = os.getenv("VERTEX_AI_REGION", "asia-northeast1")

# BigQuery Configuration (MLOps Data Capture)
BQ_DATASET = os.getenv("BQ_DATASET", "mlops_logs")
BQ_TABLE = os.getenv("BQ_TABLE", "prediction_logs")
MODEL_VERSION = os.getenv("MODEL_VERSION", "v1.0.0")

# GCS, Pub/Sub, and BigQuery clients (initialized lazily)
storage_client = None
subscriber = None
bq_client = None
prediction_client = None


class VertexAICallError(Exception):
    """Raised when Vertex AI endpoint invocation fails."""

    pass


def get_storage_client():
    """Lazy initialization of GCS client"""
    global storage_client
    if storage_client is None:
        storage_client = storage.Client(project=GCP_PROJECT_ID)
    return storage_client


def get_subscriber():
    """Lazy initialization of Pub/Sub subscriber"""
    global subscriber
    if subscriber is None:
        subscriber = pubsub_v1.SubscriberClient()
    return subscriber


def get_bigquery_client():
    """Lazy initialization of BigQuery client"""
    global bq_client
    if bq_client is None:
        bq_client = bigquery.Client(project=GCP_PROJECT_ID)
    return bq_client


def get_prediction_client():
    """Lazy initialization of Vertex AI prediction client"""
    global prediction_client
    if prediction_client is None:
        if not VERTEX_AI_REGION:
            raise VertexAICallError("VERTEX_AI_REGION is not configured")
        client_options = {
            "api_endpoint": f"{VERTEX_AI_REGION}-aiplatform.googleapis.com"
        }
        prediction_client = PredictionServiceClient(client_options=client_options)
    return prediction_client


# ============================================================================
# XML Parsing Functions (REUSED from original implementation)
# ============================================================================


def clean_numeric_value(value: str) -> float:
    """
    Clean numeric values by removing units and converting to float.

    Examples:
        "25.5℃" -> 25.5
        "102" -> 102.0
        "98.6°F" -> 98.6
    """
    # Remove common units and symbols (℃, °C, °F, Hz, etc.)
    cleaned = re.sub(r"[℃°CFHzhz\s]+", "", value)

    try:
        return float(cleaned)
    except ValueError:
        raise ValueError(f"Cannot convert '{value}' to numeric value")


def parse_legacy_xml(xml_content: bytes) -> dict:
    """
    Parse legacy XML and extract sensor data.

    Handles:
    - Dirty data with units embedded in values
    - Unnecessary tags (MetaInfo, etc.)
    - Validation of required fields
    """
    try:
        root = etree.fromstring(xml_content)

        # Extract temperature (with cleaning)
        temp_elem = root.find(".//Temp")
        if temp_elem is None or temp_elem.text is None:
            raise ValueError("Missing required field: Temp")
        temperature = clean_numeric_value(temp_elem.text)

        # Extract vibration (with cleaning)
        vib_elem = root.find(".//Vib")
        if vib_elem is None or vib_elem.text is None:
            raise ValueError("Missing required field: Vib")
        vibration = clean_numeric_value(vib_elem.text)

        # Extract MachineID for logging (optional)
        machine_id = None
        machine_elem = root.find(".//MachineID")
        if machine_elem is not None and machine_elem.text:
            machine_id = machine_elem.text

        return {
            "temperature": temperature,
            "vibration": vibration,
            "machine_id": machine_id,
        }

    except etree.XMLSyntaxError as e:
        raise ValueError(f"Invalid XML format: {str(e)}")


# ============================================================================
# GCS File Operations
# ============================================================================


def download_file_from_gcs(bucket_name: str, file_path: str, log) -> bytes:
    """Download file from GCS bucket"""
    client = get_storage_client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(file_path)

    log.info(
        "downloading_from_gcs",
        bucket=bucket_name,
        file_path=file_path,
        gcs_uri=f"gs://{bucket_name}/{file_path}",
    )
    return blob.download_as_bytes()


def move_file_in_gcs(bucket_name: str, source_path: str, dest_path: str, log):
    """Move file within GCS bucket"""
    client = get_storage_client()
    bucket = client.bucket(bucket_name)

    source_blob = bucket.blob(source_path)

    # Copy to new location
    bucket.copy_blob(source_blob, bucket, dest_path)

    # Delete original
    source_blob.delete()

    log.info(
        "file_moved_in_gcs",
        bucket=bucket_name,
        source_path=source_path,
        dest_path=dest_path,
        gcs_source=f"gs://{bucket_name}/{source_path}",
        gcs_dest=f"gs://{bucket_name}/{dest_path}",
    )


# ============================================================================
# BigQuery Data Capture (MLOps)
# ============================================================================


def insert_to_bigquery(
    request_id: str,
    temperature: float,
    vibration: float,
    anomaly_score: float,
    source_file: str,
    log,
):
    """
    Insert prediction data to BigQuery for MLOps monitoring.

    Errors are logged but do not crash the main process (availability priority).
    """
    try:
        client = get_bigquery_client()
        table_id = f"{GCP_PROJECT_ID}.{BQ_DATASET}.{BQ_TABLE}"

        rows_to_insert = [
            {
                "request_id": request_id,
                "timestamp": datetime.utcnow().isoformat(),
                "input_temperature": temperature,
                "input_vibration": int(vibration),
                "anomaly_score": anomaly_score,
                "model_version": MODEL_VERSION,
                "source_file": source_file,
            }
        ]

        errors = client.insert_rows_json(table_id, rows_to_insert)

        if errors:
            log.error("bigquery_insert_failed", errors=errors, table_id=table_id)
        else:
            log.info(
                "bigquery_insert_success",
                table_id=table_id,
                rows_inserted=1,
                source_file=source_file,
            )

    except Exception as e:
        # Log error but do NOT crash (availability priority)
        log.error(
            "bigquery_insert_exception", error=str(e), error_type=type(e).__name__
        )


# ============================================================================
# Vertex AI API Call
# ============================================================================


def _call_vertex_ai_via_endpoint(temperature: float, vibration: float, log) -> dict:
    """Call Vertex AI managed endpoint via PredictionServiceClient"""
    if not VERTEX_AI_ENDPOINT_ID:
        raise VertexAICallError("VERTEX_AI_ENDPOINT_ID is not configured")

    client = get_prediction_client()
    endpoint_path = client.endpoint_path(
        GCP_PROJECT_ID, VERTEX_AI_REGION, VERTEX_AI_ENDPOINT_ID
    )

    instance_payload = {"temperature": temperature, "vibration": vibration}
    instance_value = json_format.ParseDict(instance_payload, struct_pb2.Value())

    log.info(
        "calling_vertex_ai_endpoint",
        endpoint=endpoint_path,
        temperature=temperature,
        vibration=vibration,
    )

    try:
        response = client.predict(endpoint=endpoint_path, instances=[instance_value])
    except Exception as e:
        raise VertexAICallError(str(e)) from e

    if not response.predictions:
        raise VertexAICallError("Vertex AI endpoint returned no predictions")

    # Vertex returns a Struct that behaves like a mapping; convert safely
    first_prediction = response.predictions[0]
    prediction_dict = {k: v for k, v in first_prediction.items()}

    log.info(
        "vertex_ai_endpoint_response",
        endpoint=endpoint_path,
        full_response=prediction_dict,
    )

    return prediction_dict


async def _call_vertex_ai_via_http(temperature: float, vibration: float, log) -> dict:
    """Fallback HTTP call (local testing)"""
    json_payload = {"temperature": temperature, "vibration": vibration}

    log.info(
        "calling_vertex_ai_http",
        temperature=temperature,
        vibration=vibration,
        url=VERTEX_AI_URL,
    )

    async with httpx.AsyncClient() as client:
        response = await client.post(VERTEX_AI_URL, json=json_payload, timeout=30.0)
        response.raise_for_status()
        result = response.json()

        log.info(
            "vertex_ai_http_response",
            anomaly_score=result.get("anomaly_score"),
            full_response=result,
        )

        return result


async def call_vertex_ai(
    temperature: float, vibration: float, request_id: str, log
) -> dict:
    """Dispatch Vertex AI calls to managed endpoint or HTTP fallback"""
    if VERTEX_AI_ENDPOINT_ID:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: _call_vertex_ai_via_endpoint(temperature, vibration, log)
        )
    return await _call_vertex_ai_via_http(temperature, vibration, log)


# ============================================================================
# File Processing Pipeline
# ============================================================================


async def process_file(bucket_name: str, file_path: str, request_id: str, log) -> bool:
    """
    Process a single XML file from GCS.

    Returns True if successful, False otherwise.
    """
    filename = file_path.split("/")[-1]

    try:
        # 1. Download XML file
        xml_data = download_file_from_gcs(bucket_name, file_path, log)

        # Log raw XML (truncated for readability)
        log.info(
            "xml_downloaded",
            file_path=file_path,
            xml_size=len(xml_data),
            xml_preview=xml_data.decode("utf-8")[:500],
        )

        # 2. Parse XML
        parsed_data = parse_legacy_xml(xml_data)
        machine_id = parsed_data.get("machine_id", "unknown")

        log.info(
            "xml_parsed_successfully",
            machine_id=machine_id,
            temperature=parsed_data["temperature"],
            vibration=parsed_data["vibration"],
        )

        # 3. Call Vertex AI
        result = await call_vertex_ai(
            parsed_data["temperature"], parsed_data["vibration"], request_id, log
        )

        anomaly_score = result.get("anomaly_score", 0.0)
        log.info("prediction_successful", anomaly_score=anomaly_score)

        # 3.5 Insert to BigQuery (MLOps Data Capture)
        insert_to_bigquery(
            request_id=request_id,
            temperature=parsed_data["temperature"],
            vibration=parsed_data["vibration"],
            anomaly_score=anomaly_score,
            source_file=filename,
            log=log,
        )

        # 4. Move to processed/ folder
        dest_path = f"processed/{filename}"
        move_file_in_gcs(bucket_name, file_path, dest_path, log)

        log.info("file_processing_completed", dest_path=dest_path)

        return True

    except ValueError as e:
        # XML parsing error - move to error folder
        log.error("xml_parsing_failed", error=str(e), file_path=file_path)

        dest_path = f"error/{filename}"
        move_file_in_gcs(bucket_name, file_path, dest_path, log)

        log.info("file_moved_to_error", dest_path=dest_path, reason="xml_parse_error")
        return False

    except VertexAICallError as e:
        # Vertex AI endpoint error - move to error folder
        log.error("vertex_ai_endpoint_failed", error=str(e), file_path=file_path)

        dest_path = f"error/{filename}"
        move_file_in_gcs(bucket_name, file_path, dest_path, log)

        log.info(
            "file_moved_to_error",
            dest_path=dest_path,
            reason="vertex_ai_endpoint_error",
        )
        return False

    except httpx.HTTPStatusError as e:
        # Vertex AI API error - move to error folder
        log.error(
            "vertex_ai_api_failed",
            status_code=e.response.status_code,
            response_text=e.response.text,
            file_path=file_path,
        )

        dest_path = f"error/{filename}"
        move_file_in_gcs(bucket_name, file_path, dest_path, log)

        log.info("file_moved_to_error", dest_path=dest_path, reason="api_error")
        return False

    except Exception as e:
        # Unexpected error - do NOT move file (let Pub/Sub retry)
        log.error(
            "unexpected_processing_error",
            error=str(e),
            error_type=type(e).__name__,
            file_path=file_path,
        )
        raise


# ============================================================================
# Pub/Sub Message Handler
# ============================================================================


def pubsub_callback(message: pubsub_v1.subscriber.message.Message):
    """
    Callback for Pub/Sub messages.

    ⚠️ CRITICAL: Ack timing is important!
    - Ack only after ALL processing is complete
    - If processing fails permanently (parse error), still ack after moving to error/
    - If transient error (GCS network issue), nack to retry
    """
    # Generate unique request_id for this processing request
    request_id = str(uuid.uuid4())

    # Bind request_id to logger context
    log = logger.bind(request_id=request_id)

    try:
        # Parse Pub/Sub message
        data = json.loads(message.data.decode("utf-8"))
        file_name = data.get("name")

        if not file_name:
            log.warning(
                "no_file_name_in_message",
                pubsub_message_id=message.message_id,
                message_data=data,
            )
            message.ack()
            return

        # Only process files in input/ folder
        if not file_name.startswith("input/"):
            log.warning(
                "file_not_in_input_folder",
                file_name=file_name,
                pubsub_message_id=message.message_id,
            )
            message.ack()
            return

        log.info(
            "processing_started",
            pubsub_message_id=message.message_id,
            file_name=file_name,
        )

        # Process file (async in sync context)
        asyncio.run(process_file(GCS_BUCKET_NAME, file_name, request_id, log))

        # ✅ Ack message - file has been moved to processed/ or error/
        message.ack()
        log.info(
            "message_acknowledged",
            pubsub_message_id=message.message_id,
            file_name=file_name,
        )

    except Exception as e:
        # ❌ Unexpected error - NACK to retry
        log.error(
            "critical_error_in_callback",
            error=str(e),
            error_type=type(e).__name__,
            pubsub_message_id=message.message_id,
        )
        message.nack()
        log.info("message_nacked_for_retry", pubsub_message_id=message.message_id)


# ============================================================================
# Pub/Sub Subscriber Thread
# ============================================================================


def start_subscriber():
    """Start Pub/Sub subscriber in background thread"""
    subscriber_client = get_subscriber()
    subscription_path = subscriber_client.subscription_path(
        GCP_PROJECT_ID, PUBSUB_SUBSCRIPTION_NAME
    )

    logger.info(
        "middleware_started",
        service="legacy-middleware-gcs-watcher",
        gcs_bucket=GCS_BUCKET_NAME,
        watching_path=f"gs://{GCS_BUCKET_NAME}/input/",
        subscription_name=PUBSUB_SUBSCRIPTION_NAME,
        subscription_path=subscription_path,
    )

    # Subscribe with flow control
    flow_control = pubsub_v1.types.FlowControl(max_messages=10)

    streaming_pull_future = subscriber_client.subscribe(
        subscription_path, callback=pubsub_callback, flow_control=flow_control
    )

    logger.info(
        "listening_for_messages", subscription_path=subscription_path, max_messages=10
    )

    try:
        # Block and wait for messages
        streaming_pull_future.result()
    except KeyboardInterrupt:
        streaming_pull_future.cancel()
        logger.info("subscriber_cancelled", reason="keyboard_interrupt")
    except Exception as e:
        logger.error("subscriber_error", error=str(e), error_type=type(e).__name__)
        streaming_pull_future.cancel()


# ============================================================================
# FastAPI Endpoints (Health Check Only)
# ============================================================================


@app.get("/health")
async def health_check():
    """Health check endpoint for container monitoring"""
    return {
        "status": "healthy",
        "service": "legacy-middleware-gcs-watcher",
        "version": "2.0.0",
        "bucket": GCS_BUCKET_NAME,
        "subscription": PUBSUB_SUBSCRIPTION_NAME,
    }


@app.on_event("startup")
async def startup_event():
    """Start Pub/Sub subscriber when FastAPI starts"""
    # Start subscriber in background thread
    subscriber_thread = threading.Thread(target=start_subscriber, daemon=True)
    subscriber_thread.start()
    logger.info(
        "pubsub_subscriber_thread_started",
        thread_name=subscriber_thread.name,
        thread_daemon=True,
    )


if __name__ == "__main__":
    # Start FastAPI server (health check) and Pub/Sub subscriber
    uvicorn.run(app, host="0.0.0.0", port=8001)
