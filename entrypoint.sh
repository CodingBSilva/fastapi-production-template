#!/bin/sh
set -e

# Gunicorn reads WEB_CONCURRENCY itself, while it is still importing its own
# modules and before it loads gunicorn.conf.py, and it crashes with a bare
# traceback on an empty or non-numeric value. So this one setting is checked here:
#   - empty (a line left as `WEB_CONCURRENCY=` in .env) means "use the default",
#     so the variable is removed and gunicorn.conf.py picks the worker count;
#   - anything that is not a whole number stops the container with a clear message.
# Every other setting is validated in gunicorn.conf.py and in app/core/config.py.
if [ -z "${WEB_CONCURRENCY:-}" ]; then
  unset WEB_CONCURRENCY
else
  case "$WEB_CONCURRENCY" in
    *[!0-9]*)
      echo "Invalid configuration: WEB_CONCURRENCY must be an integer, got '$WEB_CONCURRENCY'" >&2
      exit 1
      ;;
  esac
fi

# `exec` replaces this shell with Gunicorn, so Gunicorn becomes PID 1 and
# receives SIGTERM directly when the container is stopped. Without it the shell
# would swallow the signal and the container would be killed after the grace
# period instead of shutting down cleanly.
# Extra arguments ("$@") are passed through, e.g. `docker run <image> --workers 3`.
exec gunicorn -c gunicorn.conf.py app.main:app "$@"
