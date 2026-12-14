#!/usr/bin/env sh
#
# Sourced by the git hooks to find a Python that runs. One probe order for all
# of them, matching `.claude/hooks/raven-run-hook.sh`.
#
# `python3` is not a given. A python.org install on Windows provides `python`
# and `py`, and the `python3` on PATH there is usually the Microsoft Store
# alias, which `command -v` finds but which opens the Store instead of running
# anything. So every candidate is confirmed by running `-c ""` before it is
# picked, on every platform: a stub that fails is skipped, not trusted.
#
# Sets `raven_python` (empty when none works; may be two words, `py -3`).
# Defines `raven_run_python <args>`, which runs it or fails with one line, and
# `raven_warn_old_python`.

raven_win=""
case "$(uname -s 2>/dev/null)" in
    MINGW* | MSYS* | CYGWIN* | Windows*) raven_win=1 ;;
esac
if [ "${OS:-}" = "Windows_NT" ]; then
    raven_win=1
fi
if [ -n "$raven_win" ]; then
    raven_rest="py|python|python3"
else
    raven_rest="python3|python|py"
fi

raven_python=""
while [ -n "$raven_rest" ]; do
    raven_candidate=${raven_rest%%|*}
    if [ "$raven_rest" = "$raven_candidate" ]; then raven_rest=""; else raven_rest=${raven_rest#*|}; fi
    if [ "$raven_candidate" = "py" ]; then raven_candidate="py -3"; fi
    # shellcheck disable=SC2086
    command -v ${raven_candidate%% *} >/dev/null 2>&1 || continue
    # shellcheck disable=SC2086
    if $raven_candidate -c "" >/dev/null 2>&1; then
        raven_python="$raven_candidate"
        break
    fi
done
unset raven_win raven_rest raven_candidate

raven_run_python() {
    if [ -z "$raven_python" ]; then
        echo "raven: no working Python (py, python3 or python) on PATH; the git hooks need Python 3.11 or later" >&2
        return 1
    fi
    # shellcheck disable=SC2086
    $raven_python "$@"
}

# Raven's hook scripts are written for Python 3.11 or later. An older one runs
# them until one uses newer syntax, then fails with a traceback that does not
# say why. Name the cause first; the checks still run.
raven_warn_old_python() {
    [ -n "$raven_python" ] || return 0
    # shellcheck disable=SC2086
    $raven_python -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1 ||
        echo "raven: $raven_python is older than the 3.11 that Raven's git hooks need; a check below may fail for that reason" >&2
}
