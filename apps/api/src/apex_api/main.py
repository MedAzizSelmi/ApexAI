from fastapi import APIRouter, FastAPI

from apex_api.health import router as health_router

app = FastAPI(title="Apex AI API", version="0.1.0")

v1 = APIRouter(prefix="/api/v1")


@v1.get("/version")
def version() -> dict:
    return {"name": "apex-ai", "version": app.version}


v1.include_router(health_router)
app.include_router(v1)
