#!/usr/bin/env python3
"""
Legacy System Simulator (GCS File Upload Version)

This script simulates an old industrial system that:
1. Generates XML data (not JSON!)
2. Includes "dirty" data with units embedded in values
3. Adds unnecessary metadata tags
4. **NEW**: Uploads files to GCS bucket instead of HTTP requests

This is the most common pattern in real-world legacy integration:
"We can't give you API access, but we can drop files in a shared folder"
"""

import os
import time
from datetime import datetime

from dotenv import load_dotenv
from google.cloud import storage

load_dotenv()


def generate_dirty_xml(machine_id: str, temp: float, vib: float) -> str:
    """
    Generate intentionally messy XML data to simulate legacy systems.

    Issues simulated:
    - Temperature values have units (℃) embedded
    - Unnecessary MetaInfo tags
    - Inconsistent formatting
    """
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<SensorData>
    <MetaInfo>SystemV1.0</MetaInfo>
    <Timestamp>{datetime.now().isoformat()}</Timestamp>
    <MachineID>{machine_id}</MachineID>
    <Temp>{temp}℃</Temp>
    <Vib>{int(vib)}</Vib>
    <Status>OPERATIONAL</Status>
</SensorData>"""
    return xml


def upload_to_gcs(bucket_name: str, machine_id: str, temp: float, vib: float):
    """
    Upload XML file to GCS bucket.

    The middleware will:
    1. Receive file notification via Pub/Sub
    2. Download and parse this messy XML
    3. Clean the data
    4. Convert to JSON and forward to Vertex AI
    5. Move file to processed/ or error/ folder
    """
    xml_data = generate_dirty_xml(machine_id, temp, vib)

    # Generate unique filename with timestamp
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"data_{timestamp}_{machine_id}.xml"
    gcs_path = f"input/{filename}"

    print(f"\n{'=' * 60}")
    print(f"Legacy Client: Uploading data from {machine_id}")
    print(f"{'=' * 60}")
    print("XML Payload:")
    print(xml_data)
    print(f"{'=' * 60}")

    try:
        # Initialize GCS client
        storage_client = storage.Client()
        bucket = storage_client.bucket(bucket_name)
        blob = bucket.blob(gcs_path)

        # Upload XML file
        blob.upload_from_string(xml_data, content_type="application/xml")

        print("\n✓ SUCCESS!")
        print(f"File uploaded: gs://{bucket_name}/{gcs_path}")
        print("Middleware will process this file automatically...")
        print(f"{'=' * 60}\n")

        return True

    except Exception as e:
        print(f"\n✗ ERROR: {e}")
        print(f"{'=' * 60}\n")
        return False


def main():
    """
    Simulate data drift: Machine gradually overheating over time.

    This demonstrates how to test MLOps monitoring and drift detection.
    """
    # GCS bucket name (modify if needed)
    BUCKET_NAME = os.getenv("GCS_BUCKET_NAME", "mlops-input-data-modern-to-legacy")
    BUCKET_NAME = "mlops-input-data-modern-to-legacy"
    print("""
╔══════════════════════════════════════════════════════════════╗
║         LEGACY INDUSTRIAL SYSTEM SIMULATOR v2.0              ║
║           (Data Drift Simulation - Gradual Overheating)      ║
║                                                              ║
║  This script simulates a machine gradually overheating,     ║
║  demonstrating data drift for MLOps monitoring.             ║
║                                                              ║
║  Temperature increases by 0.5°C with each reading to        ║
║  simulate equipment degradation over time.                  ║
╚══════════════════════════════════════════════════════════════╝
    """)

    print(f"Target Bucket: gs://{BUCKET_NAME}/input/\n")

    # Data drift simulation: gradual temperature increase
    base_temp = 25.0  # Starting temperature (°C)
    temp_increment = 0.5  # Increase by 0.5°C each iteration

    # Single machine with increasing temperature (data drift)
    scenarios = [
        {"vib": 102, "description": "Normal operation"},
        {"vib": 105, "description": "Slight increase"},
        {"vib": 108, "description": "Warming up"},
        {"vib": 112, "description": "Getting hot"},
        {"vib": 118, "description": "Overheating warning"},
        {"vib": 125, "description": "Critical temperature"},
    ]

    # Upload files for each scenario
    for i, scenario in enumerate(scenarios, 1):
        # Calculate temperature with drift
        temp = base_temp + (i - 1) * temp_increment
        temp_drift = (i - 1) * temp_increment

        print(f"\nScenario {i}/{len(scenarios)}: {scenario['description']}")
        print(f"Temperature: {temp:.1f}°C (drift: +{temp_drift:.1f}°C from baseline)")

        upload_to_gcs(
            BUCKET_NAME,
            "M-001",  # Same machine ID for all uploads (drift tracking)
            temp,
            scenario["vib"],
        )

        # Wait between uploads (simulating real-world timing)
        if i < len(scenarios):
            print("Waiting 3 seconds before next upload...\n")
            time.sleep(3)

    # Data drift visualization
    final_temp = base_temp + (len(scenarios) - 1) * temp_increment
    total_drift = (len(scenarios) - 1) * temp_increment

    print("\n" + "=" * 70)
    print("DATA DRIFT SIMULATION SUMMARY")
    print("=" * 70)
    print("Machine ID: M-001")
    print(f"Starting Temperature: {base_temp}°C")
    print(f"Final Temperature: {final_temp}°C")
    print(f"Total Drift: +{total_drift}°C over {len(scenarios)} readings")
    print("\nThis simulates a machine gradually overheating over time.")
    print("=" * 70)

    print("\n✓ All files uploaded!")
    print("\nNext Steps:")
    print("1. Check GCS bucket: gsutil ls gs://{}/input/".format(BUCKET_NAME))
    print("2. Middleware will automatically process the files")
    print("3. Check processed files: gsutil ls gs://{}/processed/".format(BUCKET_NAME))
    print("4. Check BigQuery for drift analysis:")
    print("   bq query --use_legacy_sql=false \\")
    print("     'SELECT input_temperature, anomaly_score, timestamp")
    print("      FROM `mlops_logs.prediction_logs`")
    print('      WHERE source_file LIKE "%M-001%"')
    print("      ORDER BY timestamp ASC'")
    print("\nKey Takeaway:")
    print("By capturing all prediction data in BigQuery, you can detect")
    print("data drift and trigger model retraining when needed!")


if __name__ == "__main__":
    main()
