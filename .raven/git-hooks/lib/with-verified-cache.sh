#!/usr/bin/env sh
#
# Skip a heavy verification command when the current commit already passed it
# against a clean working tree, so back-to-back runs (a manual `just check`
# right before `git push`, or a rejected push followed by `git pull --rebase
# && git push`) don't repeat identical work.
#
# Correctness rules:
#   - A stamp credits exactly the commit the run checked: HEAD must be the
#     same at the start and the end of the run, with a clean tree at both
#     ends. A commit made while the run is in progress (a backgrounded
#     `just check` is normal) changes HEAD, so the run credits nothing.
#   - The stamp is written ONLY after the command exits 0. A partial, failed,
#     or interrupted run never writes it, so it can never be mistaken for a
#     full pass.
#   - The stamp is keyed by <label>, so independently-cached commands (e.g.
#     "check-fast" vs "check") keep separate stamps -- a partial gate can't
#     satisfy a fuller one.
#   - "Clean tree" means `git status --porcelain` is empty (untracked,
#     non-ignored files count as dirty). Any uncommitted change or new commit
#     invalidates the stamp for free.
#   - The stamp is an optimization, never a correctness dependency: a
#     missing, unreadable, or unwritable stamp simply falls through to
#     running the command.
#   - --force skips the cache *read* (the command always runs) but still
#     performs the cache *write* on success. Raven's pre-push hook uses this
#     when it cannot trust the cache: a push whose local ref differs from
#     this worktree's HEAD proves nothing about that HEAD having been
#     vetted, but if HEAD itself still passes here, that success is worth
#     recording for a later push of HEAD itself.
#
# A `just check` recipe cannot wrap its own dependencies, so it brackets them
# instead: its first dependency runs `--begin`, which records the starting
# HEAD and a run id in `verified-<label>.pending` (only from a clean tree),
# and its last line runs `--finish`, which consumes that marker and stamps
# only if it names the current HEAD and the same run id. The run id is the
# `just` process id (`$PPID` in a recipe line). `just --no-deps check`, or a
# marker left behind by an earlier failed run, therefore credits nothing.
#
# The `check` recipe shipped before that ended with `with-verified-cache.sh
# check true`, which stamps whatever HEAD is when the recipe's last line runs.
# A justfile customized before then keeps that line, so a wrapped `true`
# credits nothing and prints the recipe shape to switch to.
#
# Usage: with-verified-cache.sh [--force] <label> <command> [args...]
#        with-verified-cache.sh --begin|--finish <label> <run-id>

mode=run
case "$1" in
--force) mode=force ;;
--begin) mode=begin ;;
--finish) mode=finish ;;
esac
[ "$mode" = run ] || shift

case "$mode" in
begin | finish) [ "$#" -eq 2 ] ;;
*) [ "$#" -ge 2 ] ;;
esac || {
    echo "usage: $0 [--force] <label> <command> [args...]" >&2
    echo "       $0 --begin|--finish <label> <run-id>" >&2
    exit 2
}

label="$1"
shift

if [ "$mode" != begin ] && [ "$mode" != finish ] && [ "$#" -eq 1 ] && [ "$1" = true ]; then
    echo "with-verified-cache.sh: '$label true' is the old \`check\` recipe line and no longer records a pass." >&2
    echo "  Update the justfile: make \`_verify-begin\` the first dependency of \`check\`" >&2
    echo "  and end it with \`with-verified-cache.sh --finish $label \"\$PPID\"\`, as the shipped justfile does." >&2
    exit 0
fi

git_dir=$(git rev-parse --git-dir 2>/dev/null) || git_dir=""
if [ -z "$git_dir" ]; then
    case "$mode" in
    begin | finish) exit 0 ;;
    *) exec "$@" ;;
    esac
fi

# On an unborn HEAD (no commits yet), `git rev-parse HEAD` exits non-zero but
# still echoes the literal unresolved arg "HEAD" to stdout (its fallback
# pathspec-passthrough behavior) -- checking the exit status directly, not
# just whether stdout came back non-empty, is what keeps that garbage out of
# head_sha.
current_head() {
    git rev-parse HEAD 2>/dev/null || return 1
}
head_sha=$(current_head) || head_sha=""
stamp="$git_dir/verified-$label"
pending="$stamp.pending"

is_clean() {
    [ -z "$(git status --porcelain 2>/dev/null)" ]
}

# Stamp head_sha if it is still HEAD and the tree is still clean.
stamp_if_unchanged() {
    [ -n "$head_sha" ] && [ "$head_sha" = "$(current_head)" ] && is_clean &&
        { printf '%s\n' "$head_sha" >"$stamp"; } 2>/dev/null
}

case "$mode" in
begin)
    rm -f "$pending" 2>/dev/null
    if [ -n "$head_sha" ] && is_clean; then
        printf '%s %s\n' "$head_sha" "$1" >"$pending" 2>/dev/null
    fi
    exit 0
    ;;
finish)
    marker=$(cat "$pending" 2>/dev/null)
    rm -f "$pending" 2>/dev/null
    [ "$marker" = "$head_sha $1" ] && stamp_if_unchanged
    exit 0
    ;;
esac

if [ "$mode" = run ] && [ -n "$head_sha" ] && is_clean \
    && [ "$head_sha" = "$(cat "$stamp" 2>/dev/null)" ]; then
    echo "✓ $label already passed for ${head_sha} against a clean tree -- skipping." >&2
    exit 0
fi

started_clean=0
is_clean && started_clean=1

status=0
"$@" || status=$?

if [ "$status" -eq 0 ] && [ "$started_clean" -eq 1 ]; then
    stamp_if_unchanged
fi

exit "$status"
