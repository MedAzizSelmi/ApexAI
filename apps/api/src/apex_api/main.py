from fastapi import APIRouter, FastAPI

app = FastAPI(title="Apex AI API", version="0.1.0")

v1 = APIRouter(prefix="/api/v1")


@v1.get("/health")
def health() -> dict:
    return {"status": "ok"}


@v1.get("/version")
def version() -> dict:
    return {"name": "apex-ai", "version": app.version}


app.include_router(v1)
