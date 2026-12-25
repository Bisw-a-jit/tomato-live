import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://tomato:tomato@localhost:5432/tomato")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
JWT_SECRET = os.environ["JWT_SECRET"]  # no default: a public repo must not hold a usable secret
ENABLE_EVAL_HOOKS = os.getenv("ENABLE_EVAL_HOOKS", "false").lower() == "true"
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]  # the brief's tests sign with whsec_aiopen_r2_test
OFFER_TTL_SECONDS = float(os.getenv("OFFER_TTL_SECONDS", "30"))
DISPATCH_RADIUS_KM = float(os.getenv("DISPATCH_RADIUS_KM", "10"))
RIDER_OFFLINE_SECONDS = float(os.getenv("RIDER_OFFLINE_SECONDS", "60"))
RUN_DISPATCH_WORKER = os.getenv("RUN_DISPATCH_WORKER", "true").lower() == "true"
DISPATCH_WORKERS = int(os.getenv("DISPATCH_WORKERS", "4"))
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")  # optional: without it, support answers use the rule-based path
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL")        # optional: seeds an admin account at startup
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")
GIVE_UP_MINUTES = float(os.getenv("GIVE_UP_MINUTES", "15"))  # READY orders nobody takes in this time are cancelled
