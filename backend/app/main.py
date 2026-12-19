"""
TraceLens FastAPI application entry point.

Run locally with:
    uvicorn app.main:app --reload
"""

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.api.triage_routes import router as triage_router

app = FastAPI(
    title="TraceLens",
    description="AI-assisted RTL vs. TLM simulation trace debugger",
    version="0.1.0",
)

# Allow the Next.js dev server (localhost:3000) to call this API directly
# from the browser. In production this should be locked down to the actual
# deployed frontend domain instead of allowing all origins.
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("TRACELENS_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(triage_router)


@app.get("/health")
def health_check():
    return {"status": "ok"}
