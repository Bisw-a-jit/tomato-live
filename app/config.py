import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://tomato:tomato@localhost:5432/tomato")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
JWT_SECRET = os.environ["JWT_SECRET"]  # no default: a public repo must not hold a usable secret
ENABLE_EVAL_HOOKS = os.getenv("ENABLE_EVAL_HOOKS", "false").lower() == "true"
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]  # the brief's tests sign with whsec_aiopen_r2_test
