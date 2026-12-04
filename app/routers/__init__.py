"""API routers package for the Society Gate ANPR application."""

from app.routers import alerts, auth, detect, logs, vehicles

__all__ = ["alerts", "auth", "detect", "logs", "vehicles"]
