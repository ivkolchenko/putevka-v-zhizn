"""Run a production Python entry point with only the structured log stream exported."""

import logging
import logging.config
import os
import runpy
import sys
import threading

import structured_logging as logs


def main():
    service, invocation, target, *args = sys.argv[1:]
    sys.argv[:] = [target, *args]
    if not logs.STRUCTURED:
        run_target(invocation, target)
        return

    logs.LOG_STDOUT = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    logs.LOG_STDERR = os.fdopen(os.dup(2), "w", encoding="utf-8", buffering=1)
    sys.stdout.flush()
    sys.stderr.flush()
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
    logging.raiseExceptions = False
    logging.config.dictConfig(logs.production_config(service, os.getenv("LOG_LEVEL", "INFO").upper()))
    logger = logging.getLogger("production_entry")

    def thread_error(args):
        if args.exc_type is not SystemExit:
            logs.event_log(logger, logging.ERROR, "thread_failed", exc_info=(
                args.exc_type, args.exc_value, args.exc_traceback,
            ))

    threading.excepthook = thread_error
    try:
        run_target(invocation, target)
    except SystemExit as exc:
        if exc.code not in (None, 0):
            logs.event_log(logger, logging.ERROR, "process_failed", exc_info=True)
        raise
    except Exception:
        logs.event_log(logger, logging.ERROR, "process_failed", exc_info=True)
        raise SystemExit(1) from None


def run_target(invocation, target):
    if invocation == "-m":
        runpy.run_module(target, run_name="__main__", alter_sys=True)
    elif target == "-":
        exec(compile(sys.stdin.read(), "<stdin>", "exec"), {"__name__": "__main__"})
    else:
        runpy.run_path(target, run_name="__main__")


if __name__ == "__main__":
    main()
