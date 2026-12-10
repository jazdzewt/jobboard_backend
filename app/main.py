from fastapi import FastAPI

from app.api.routes import health
from app.config import settings

app = FastAPI(title="JobBoard backend API", debug=settings.debug)

app.include_router(health.router, prefix="/api", tags=["health"])
