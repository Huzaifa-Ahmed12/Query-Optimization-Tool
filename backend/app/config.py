"""Settings of the API. Everything can be changed with environment variables - nothing secret is stored in code.

  OPT_DSN      PostgreSQL connection string, default "dbname=optdb user=postgres host=localhost port=5432"
               (the password is NOT part of it: set PGPASSWORD in the terminal, as for the command line tools)
  OPT_STATS    path of stats.json (default: <project folder>/stats.json)
  OPT_ORIGINS  comma separated list of allowed browser origins (default http://localhost:3000)
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]            # the project folder (E:\Query Optimizer Tool)

DSN = os.environ.get("OPT_DSN", "dbname=optdb user=postgres host=localhost port=5432")
STATS_PATH = Path(os.environ.get("OPT_STATS", str(ROOT / "stats.json")))
ORIGINS = [o.strip() for o in os.environ.get("OPT_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()]