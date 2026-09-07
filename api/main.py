"""
Compatibility entrypoint for deployments that use:
    uvicorn api.main:app

The actual FastAPI application and lifespan are defined in the
project root main.py. This module only re-exports them.

DO NOT put a second FastAPI application here.
"""

from main import app, lifespan

__all__ = ["app", "lifespan"]
