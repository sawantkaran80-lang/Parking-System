"""FastAPI application entry point for the Society Gate ANPR system."""

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import SessionLocal, init_db, seed_initial_data
from app.routers import alerts, auth, demo, detect, logs, users, vehicles
from app.routes import parking

BASE_DIR = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run startup tasks before serving requests: create tables and seed data."""
    init_db()
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="Society Gate Vehicle Number Plate Reader",
    description="ANPR system for Indian residential society gate monitoring.",
    version="0.2.0",
    lifespan=lifespan,
)

# Enable CORS so local frontend tools or separate hosts can call the API.
cors_origins_env = os.getenv("CORS_ORIGINS", "*")
allow_origins = [origin.strip() for origin in cors_origins_env.split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register API routers.
app.include_router(auth.router)
app.include_router(vehicles.router)
app.include_router(logs.router)
app.include_router(alerts.router)
app.include_router(detect.router)
app.include_router(demo.router)
app.include_router(users.router)
app.include_router(parking.router)

# Mount static assets (CSS/JS) and HTML templates for the web dashboard.
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.get("/", response_class=HTMLResponse)
def home_page(request: Request):
    """Render the web dashboard page."""
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"title": "Society Gate ANPR Dashboard"},
    )


@app.get("/health")
def health_check():
    """Simple health check endpoint to verify the server is running."""
    return {"status": "ok"}
