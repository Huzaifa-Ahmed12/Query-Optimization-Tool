"""Request bodies of the API (FastAPI validates them automatically)."""
from pydantic import BaseModel, Field


class OptimizeRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    max_dp: int = Field(default=8, ge=2, le=12, description="largest query solved with dynamic programming")
    analyze: bool = Field(default=False, description="also count the real rows (needs the database)")


class BenchmarkRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    repeats: int = Field(default=3, ge=1, le=10)
    timeout: float = Field(default=30, ge=1, le=120, description="seconds per run")
    naive_timeout: float = Field(default=10, ge=1, le=120)
    include_naive: bool = True
    parallel: bool = False
    max_dp: int = Field(default=8, ge=2, le=12)