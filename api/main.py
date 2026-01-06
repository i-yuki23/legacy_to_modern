from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, validator
from typing import List, Union
import random

app = FastAPI(title="Vertex AI Prediction API", version="1.0.0")


class PredictionInput(BaseModel):
    """Input schema for prediction endpoint"""
    temperature: float = Field(..., description="Temperature reading in Celsius")
    vibration: float = Field(..., description="Vibration reading")

    @validator('temperature')
    def validate_temperature(cls, v):
        if v < -50 or v > 150:
            raise ValueError('Temperature must be between -50 and 150')
        return v

    @validator('vibration')
    def validate_vibration(cls, v):
        if v < 0:
            raise ValueError('Vibration must be non-negative')
        return v


class PredictionOutput(BaseModel):
    """Output schema for prediction endpoint"""
    anomaly_score: float = Field(..., description="Anomaly score between 0 and 1")


class VertexPredictionRequest(BaseModel):
    """Vertex AI wraps payload inside an instances array"""
    instances: List[PredictionInput]


class VertexPredictionResponse(BaseModel):
    """Vertex AI expects predictions array in the response"""
    predictions: List[PredictionOutput]


@app.get("/health")
async def health_check():
    """Health check endpoint for Vertex AI"""
    return {
        "status": "healthy",
        "service": "vertex-ai-prediction",
        "version": "1.0.0"
    }


@app.post("/predict", response_model=Union[PredictionOutput, VertexPredictionResponse])
async def predict(input_data: Union[PredictionInput, VertexPredictionRequest]):
    """
    Prediction endpoint that receives clean JSON data.

    In a real scenario, this would call an actual ML model.
    For this demo, we simulate anomaly detection with a simple heuristic.
    """
    try:
        instance: PredictionInput
        if isinstance(input_data, VertexPredictionRequest):
            if not input_data.instances:
                raise HTTPException(status_code=400, detail="instances array is empty")
            instance = input_data.instances[0]
        else:
            instance = input_data

        # Simulate anomaly detection (replace with actual model inference)
        # High temperature or high vibration = higher anomaly score
        temp_factor = max(0, (instance.temperature - 20) / 50)  # normalized
        vib_factor = max(0, (instance.vibration - 50) / 100)    # normalized

        # Combine factors with some randomness for demo purposes
        base_score = (temp_factor + vib_factor) / 2
        anomaly_score = min(1.0, max(0.0, base_score + random.uniform(-0.1, 0.1)))

        prediction = PredictionOutput(anomaly_score=round(anomaly_score, 2))

        if isinstance(input_data, VertexPredictionRequest):
            return VertexPredictionResponse(predictions=[prediction])

        return prediction

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={
                "error": "Prediction failed",
                "message": str(e)
            }
        )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
