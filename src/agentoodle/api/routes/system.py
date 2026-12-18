from fastapi import APIRouter

from agentoodle.config import get_settings
from agentoodle.llm.ollama import OllamaClient, OllamaError

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"status": "ok", "service": get_settings().app_name}


@router.get("/api/v1/ollama/status")
async def ollama_status():
    try:
        return await OllamaClient().health()
    except OllamaError as exc:
        return {"connected": False, "error": str(exc)}
