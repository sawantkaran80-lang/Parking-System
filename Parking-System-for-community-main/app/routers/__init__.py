"""API routers package for the Society Gate ANPR application."""

from app.routers import alerts, auth, demo, detect, logs, users, vehicles

__all__ = ["alerts", "auth", "demo", "detect", "logs", "users", "vehicles"]
