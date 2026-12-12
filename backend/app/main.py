"""
FastAPI backend of the mini query optimizer.

Start it from the project folder (E:\\Query Optimizer Tool):
    uvicorn backend.app.main:app --reload --port 8000
Interactive documentation (generated automatically): http://localhost:8000/docs
"""
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, service
from .examples import EXAMPLES
from .schemas import BenchmarkRequest, OptimizeRequest

app = FastAPI(title="Mini Query Optimizer API", version="1.0.0",
              description="Cost-based query optimizer: parse, rewrite, join order search, EXPLAIN, benchmark.")

app.add_middleware(CORSMiddleware, allow_origins=config.ORIGINS, allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(service.ApiError)
async def api_error_handler(_: Request, exc: service.ApiError):
    return JSONResponse(status_code=exc.status, content={"error": exc.kind, "message": exc.message})


@app.get("/api/health", tags=["system"])
def health():
    """Is the API up, are the statistics loaded, can it reach PostgreSQL?"""
    return service.health()


@app.get("/api/schema", tags=["catalog"])
def schema():
    """Tables, columns, statistics and indexes the optimizer knows about (from stats.json)."""
    return service.schema()


@app.post("/api/reload-stats", tags=["catalog"])
def reload_stats():
    """Read stats.json again (after collect_stats was run)."""
    service.get_catalog(reload=True)
    return {"reloaded": True}


@app.get("/api/examples", tags=["catalog"])
def examples():
    return {"examples": EXAMPLES}


@app.post("/api/optimize", tags=["optimizer"])
def optimize(req: OptimizeRequest):
    """Features 1-6: parse, rewrite, choose the join order, cost the plan, produce EXPLAIN output."""
    return service.optimize(req.sql, req.max_dp, req.analyze)


@app.post("/api/benchmark", status_code=202, tags=["benchmark"])
def start_benchmark(req: BenchmarkRequest):
    """Feature 7: start a benchmark in the background. Poll GET /api/benchmark/{id} for progress."""
    return service.start_benchmark(req)


@app.get("/api/benchmark/{job_id}", tags=["benchmark"])
def benchmark_status(job_id: str):
    return service.get_job(job_id)