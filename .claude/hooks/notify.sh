#!/usr/bin/env bash
# Desktop notification. Two callers:
#
#   1. the Notification hook in settings.json — fires when Claude needs
#      permission or has been waiting on you for ~60s. Reads the event JSON
#      on stdin and pulls .message out of it.
#   2. a skill at a human gate — `notify.sh "tests ready for your review"`.
#      /feature and /fix call it when they stop and hand you something.
#
# Never fails the caller: every path exits 0. A missing notifier degrades to
# a terminal bell rather than breaking the hook.
set -uo pipefail

title="claude-code"
[ -n "${CLAUDE_PROJECT_DIR:-}" ] && title="claude-code · $(basename "$CLAUDE_PROJECT_DIR")"

if [ $# -gt 0 ]; then
  msg="$*"
else
  # hook mode: the event JSON arrives on stdin
  msg="$(cat 2>/dev/null || true)"
  if command -v jq >/dev/null 2>&1 && [ -n "$msg" ]; then
    msg="$(printf '%s' "$msg" | jq -r '.message // "needs your input"' 2>/dev/null || echo "needs your input")"
  else
    msg="needs your input"
  fi

  # ONLY notify when Claude is actually blocked on the human. The Notification
  # event also fires for things that are merely informational — those must stay
  # silent, or the banner becomes noise and gets ignored exactly when it matters.
  case "$(printf '%s' "$msg" | tr '[:upper:]' '[:lower:]')" in
    *permission*|*"waiting for your input"*|*"needs your input"*|*approve*|*confirm*) ;;
    *) exit 0 ;;
  esac
fi
[ -z "$msg" ] && msg="needs your input"

# Testing this script should never pop a real banner. NOTIFY_DRY_RUN=1 prints
# the decision and sends nothing.
if [ -n "${NOTIFY_DRY_RUN:-}" ]; then
  printf 'would notify: %s — %s\n' "$title" "$msg"
  exit 0
fi

case "$(uname -s)" in
  Darwin)
    # osascript takes an AppleScript string literal — escape \ and " or a
    # message containing a quote silently produces no notification at all.
    esc() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
    via_osascript() {
      osascript -e "display notification \"$(esc "$msg")\" with title \"$(esc "$title")\" sound name \"Glass\"" \
        >/dev/null 2>&1 || printf '\a'
    }
    # Print the folder (or .code-workspace) open in the VS Code window that owns
    # this terminal; it can differ from the project dir, e.g. a parent folder.
    # The git extension names its socket after sha256(<workspace storage>/vscode.git),
    # an internal detail: if it ever changes, nothing matches and we fall back.
    vscode_target() {
      local id ws uri
      id="${VSCODE_GIT_IPC_HANDLE##*/vscode-git-}"; id="${id%.sock}"
      [ -n "$id" ] && command -v jq >/dev/null 2>&1 || return 1
      while IFS= read -r ws; do
        case "$(printf '%s' "${ws%/}/vscode.git" | shasum -a 256)" in
          "$id"*)
            uri="$(jq -r '.folder // .workspace // empty' "${ws%/}/workspace.json" 2>/dev/null)"
            case "$uri" in file://*) ;; *) return 1 ;; esac
            uri="${uri#file://}"
            printf '%b' "${uri//%/\\x}"   # decode %20 etc.
            return 0 ;;
        esac
      done < <(ls -td "$HOME/Library/Application Support/Code/User/workspaceStorage"/*/ 2>/dev/null)
      return 1
    }
    # macOS attributes osascript banners to Script Editor, so clicking one opens
    # that. terminal-notifier (`brew install terminal-notifier`) lets a click
    # return to the app Claude runs in; without it, fall back to osascript.
    app="${__CFBundleIdentifier:-}"
    if command -v terminal-notifier >/dev/null 2>&1 && [ -n "$app" ]; then
      if [ "$app" = "com.microsoft.VSCode" ]; then
        # opening what a window already has open focuses that window
        target="$(VSCODE_GIT_IPC_HANDLE="${VSCODE_GIT_IPC_HANDLE:-}" vscode_target)"
        [ -e "$target" ] || target="${CLAUDE_PROJECT_DIR:-$PWD}"
        click=(-execute "open -b $app $(printf '%q' "$target")")
      else
        click=(-activate "$app")
      fi
      terminal-notifier -title "$title" -message "$msg" -sound Glass "${click[@]}" \
        >/dev/null 2>&1 || via_osascript
    else
      via_osascript
    fi
    ;;
  Linux)
    if command -v notify-send >/dev/null 2>&1; then
      notify-send "$title" "$msg" >/dev/null 2>&1 || printf '\a'
    else
      printf '\a'
    fi
    ;;
  *) printf '\a' ;;
esac

# --- Telegram ----------------------------------------------------------------
# Opt-in: skipped entirely when the vars are unset, so this stays safe to commit.
# Config comes from the repo-root .env.claude (see .env.claude.example) — copy it to
# .env.claude and fill it in. .env.claude is gitignored; never put the token in settings.json.
#
#   token:   message @BotFather -> /newbot
#   chat id: message your bot once, then read
#            https://api.telegram.org/bot<TOKEN>/getUpdates
#
# Runs in the background behind a hard 5s timeout, so a dead network delays the
# hook by seconds instead of hanging it.

if [ -f "${CLAUDE_PROJECT_DIR:-.}/.env.claude" ]; then
  # shellcheck disable=SC1090
  set -a; . "${CLAUDE_PROJECT_DIR:-.}/.env.claude" 2>/dev/null || true; set +a
fi

# Failing silently is right for a hook and wrong for setup: a typo'd token
# looks exactly like "not configured". NOTIFY_DEBUG=1 surfaces the API reply.
#   NOTIFY_DEBUG=1 .claude/hooks/notify.sh test
out=/dev/null; err=(); [ -n "${NOTIFY_DEBUG:-}" ] && { out=/dev/stderr; err=(-S); }

if [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_CHAT_ID:-}" ]; then
  curl -s ${err[@]+"${err[@]}"} -m 5 -o "$out" \
    -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
    -d chat_id="${TELEGRAM_CHAT_ID}" \
    --data-urlencode "text=${title}: ${msg}" 2>>"$out" &
  wait 2>/dev/null || true
fi

exit 0
