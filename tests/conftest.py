import os

# Pin the configuration before the app is imported so tests behave the same
# regardless of any local .env file or shell environment. Real environment
# variables take precedence over .env values, so these always win.
os.environ["ENVIRONMENT"] = "test"
os.environ["ENABLE_DOCS"] = "true"
os.environ["ENABLE_METRICS"] = "true"
os.environ["ENABLE_HSTS"] = "false"
os.environ["ALLOWED_ORIGINS"] = ""
os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)
