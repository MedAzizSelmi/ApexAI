from apex_core.config import get_settings
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from apex_api.agent import router as agent_router
from apex_api.health import router as health_router

app = FastAPI(title="Apex AI API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

v1 = APIRouter(prefix="/api/v1")


@v1.get("/version")
def version() -> dict:
    return {"name": "apex-ai", "version": app.version}


v1.include_router(health_router)
v1.include_router(agent_router)
app.include_router(v1)
