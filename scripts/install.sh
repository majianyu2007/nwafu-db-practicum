#!/usr/bin/env bash
set -euo pipefail

SKILL_NAME="nwafu-db-practicum"
MANAGED_MARKER=".nwafu-db-practicum-managed"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd -P)"

HARNESS=""
CUSTOM_TARGET=""
COPY_MODE=0
DO_UPDATE=0
DRY_RUN=0
UNINSTALL=0
SKIP_DOCTOR=0

usage() {
  cat <<'EOF'
Usage: scripts/install.sh [options]

Install, update, or uninstall nwafu-db-practicum across Agent harnesses
on macOS and Linux. Uses symlinks by default (or --copy for standalone copy).

Options:
  --harness <name>   Target harness: agents | antigravity | claude | codex | all
                     If omitted (and no --target), auto-detects existing harness
                     directories, falling back to 'agents' (~/.agents/skills).
  --target <dir>     Install into a custom directory. If the basename is not
                     'nwafu-db-practicum', installs to '<dir>/nwafu-db-practicum'.
  --copy             Copy skill files instead of creating a symlink.
  --update           Run 'git pull --ff-only' first (only if working tree is clean).
  --dry-run          Print planned actions without making any changes.
  --uninstall        Remove installed symlink or verified copy from target(s).
  --skip-doctor      Skip running scripts/doctor.py after install/update.
  -h, --help         Show this help message.

Harness paths:
  agents       ~/.agents/skills/nwafu-db-practicum
  antigravity  ~/.gemini/config/skills/nwafu-db-practicum
  claude       ~/.claude/skills/nwafu-db-practicum
  codex        ~/.codex/skills/nwafu-db-practicum
EOF
}

log() {
  printf '%s\n' "$*"
}

warn() {
  printf 'WARNING: %s\n' "$*" >&2
}

err() {
  printf 'ERROR: %s\n' "$*" >&2
}

redact_home() {
  local p="$1"
  if [[ "$p" == "$HOME" ]]; then
    printf '~'
  elif [[ "$p" == "$HOME/"* ]]; then
    printf '~/%s' "${p#"$HOME/"}"
  else
    printf '%s' "$p"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --harness)
      [[ $# -ge 2 ]] || { err "Missing value for --harness"; usage >&2; exit 2; }
      HARNESS="$2"
      shift 2
      ;;
    --target)
      [[ $# -ge 2 ]] || { err "Missing value for --target"; usage >&2; exit 2; }
      CUSTOM_TARGET="$2"
      shift 2
      ;;
    --copy)
      COPY_MODE=1
      shift
      ;;
    --update)
      DO_UPDATE=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    --skip-doctor)
      SKIP_DOCTOR=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      err "Unknown option: $1"
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$UNINSTALL" -eq 1 && "$DO_UPDATE" -eq 1 ]]; then
  err "Cannot combine --uninstall and --update."
  exit 2
fi

if [[ -n "$HARNESS" && -n "$CUSTOM_TARGET" ]]; then
  err "Use either --harness or --target, not both."
  exit 2
fi

harness_dest() {
  case "$1" in
    agents) printf '%s/.agents/skills/%s' "$HOME" "$SKILL_NAME" ;;
    antigravity) printf '%s/.gemini/config/skills/%s' "$HOME" "$SKILL_NAME" ;;
    claude) printf '%s/.claude/skills/%s' "$HOME" "$SKILL_NAME" ;;
    codex) printf '%s/.codex/skills/%s' "$HOME" "$SKILL_NAME" ;;
    *) return 1 ;;
  esac
}

harness_root() {
  case "$1" in
    agents) printf '%s/.agents' "$HOME" ;;
    antigravity) printf '%s/.gemini/config' "$HOME" ;;
    claude) printf '%s/.claude' "$HOME" ;;
    codex) printf '%s/.codex' "$HOME" ;;
    *) return 1 ;;
  esac
}

is_verified_skill_dir() {
  local dir="$1"
  [[ -d "$dir" && -f "$dir/SKILL.md" ]] || return 1
  grep -Eq '^name:[[:space:]]*nwafu-db-practicum[[:space:]]*$' "$dir/SKILL.md"
}

is_managed_skill_dir() {
  local dir="$1"
  local marker="$dir/$MANAGED_MARKER"
  is_verified_skill_dir "$dir" || return 1
  [[ -f "$marker" && ! -L "$marker" ]] || return 1
  grep -Eq '^skill=nwafu-db-practicum$' "$marker"
}

detect_skill_version() {
  if [[ -d "$REPO_ROOT/.git" ]] && command -v git >/dev/null 2>&1; then
    local rev
    rev="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || true)"
    if [[ -n "$rev" ]]; then
      printf '%s' "$rev"
      return 0
    fi
  fi
  printf 'unknown'
}

write_managed_marker() {
  local dir="$1"
  local mode="${2:-copy}"
  local ver
  ver="$(detect_skill_version)"
  local ts
  ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  cat > "$dir/$MANAGED_MARKER" <<EOF
skill=$SKILL_NAME
managed_by=install.sh
install_mode=$mode
version=$ver
installed_at=$ts
EOF
}

resolve_real_path() {
  local p="$1"
  if [[ -d "$p" ]]; then
    (cd "$p" && pwd -P)
  else
    local parent
    parent="$(dirname "$p")"
    local base
    base="$(basename "$p")"
    if [[ -d "$parent" ]]; then
      printf '%s/%s' "$(cd "$parent" && pwd -P)" "$base"
    else
      printf '%s' "$p"
    fi
  fi
}

resolve_custom_target() {
  local raw="$1"
  # Expand leading ~ if passed quoted
  if [[ "$raw" == "~" ]]; then
    raw="$HOME"
  elif [[ "$raw" == "~/"* ]]; then
    raw="$HOME/${raw#\~/}"
  fi
  # Strip trailing slash unless root
  while [[ "$raw" != "/" && "$raw" == */ ]]; do
    raw="${raw%/}"
  done
  local base
  base="$(basename "$raw")"
  if [[ "$base" == "$SKILL_NAME" ]]; then
    printf '%s' "$raw"
  else
    printf '%s/%s' "$raw" "$SKILL_NAME"
  fi
}

run_git_update() {
  if [[ ! -d "$REPO_ROOT/.git" ]]; then
    warn "Not a git repository ($(redact_home "$REPO_ROOT")); skipping --update."
    return 0
  fi
  if ! command -v git >/dev/null 2>&1; then
    err "git is required for --update."
    return 1
  fi
  local dirty
  dirty="$(git -C "$REPO_ROOT" status --porcelain)"
  if [[ -n "$dirty" ]]; then
    err "Working tree has uncommitted changes; refusing to run 'git pull --ff-only'."
    return 1
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] Would run: git -C \"$(redact_home "$REPO_ROOT")\" pull --ff-only"
    return 0
  fi
  log "Updating repository with 'git pull --ff-only'..."
  git -C "$REPO_ROOT" pull --ff-only
}

copy_skill_tree() {
  local src="$1"
  local dst="$2"
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$src" "$dst" <<'PY'
import fnmatch
import shutil
import sys
from pathlib import Path

src = Path(sys.argv[1]).resolve()
dst = Path(sys.argv[2])

EXCLUDE_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "venv",
    "node_modules",
    "secrets",
    "chrome-profile",
    "user-data-dir",
    ".vscode",
    ".idea",
}
EXCLUDE_FILE_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.pyd",
    ".DS_Store",
    "._*",
    ".env",
    ".env.*",
    "*cookies*.json",
    "*session*.json",
    "browser-state.json",
    "*.cookies",
    "*.pdf",
    "*.log",
    "*.tmp",
    "*.bak",
    "*.swp",
    "*.swo",
    ".nwafu-db-practicum-managed",
)

def ignore_fn(_dirpath: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if name in EXCLUDE_DIRS:
            ignored.add(name)
            continue
        for pat in EXCLUDE_FILE_PATTERNS:
            if fnmatch.fnmatch(name, pat):
                ignored.add(name)
                break
    return ignored

shutil.copytree(src, dst, symlinks=False, ignore=ignore_fn)
PY
  else
    err "python3 is required for --copy mode."
    return 1
  fi
}

TARGETS=()
if [[ -n "$CUSTOM_TARGET" ]]; then
  TARGETS+=("$(resolve_custom_target "$CUSTOM_TARGET")")
elif [[ -n "$HARNESS" ]]; then
  case "$HARNESS" in
    all)
      for h in agents antigravity claude codex; do
        TARGETS+=("$(harness_dest "$h")")
      done
      ;;
    agents|antigravity|claude|codex)
      TARGETS+=("$(harness_dest "$HARNESS")")
      ;;
    *)
      err "Invalid --harness value: $HARNESS (expected agents|antigravity|claude|codex|all)"
      exit 2
      ;;
  esac
else
  # Auto-detect existing harness roots; fall back to ~/.agents/skills
  for h in agents antigravity claude codex; do
    root="$(harness_root "$h")"
    if [[ -d "$root" ]]; then
      TARGETS+=("$(harness_dest "$h")")
    fi
  done
  if [[ "${#TARGETS[@]}" -eq 0 ]]; then
    TARGETS+=("$(harness_dest agents)")
  fi
fi

if [[ "$DO_UPDATE" -eq 1 ]]; then
  run_git_update
fi

# Refresh repo sanity before installing
if [[ "$UNINSTALL" -eq 0 && ! -f "$REPO_ROOT/SKILL.md" ]]; then
  err "SKILL.md not found in repository root: $(redact_home "$REPO_ROOT")"
  exit 1
fi

install_one() {
  local dest="$1"
  local display_dest
  display_dest="$(redact_home "$dest")"
  local dest_parent
  dest_parent="$(dirname "$dest")"
  local resolved_dest
  resolved_dest="$(resolve_real_path "$dest")"

  if [[ "$resolved_dest" == "$REPO_ROOT" && ! -L "$dest" ]]; then
    warn "Target is the repository root itself ($display_dest); skipping."
    return 0
  fi

  if [[ -L "$dest" ]]; then
    local link_target
    link_target="$(resolve_real_path "$dest")"
    if [[ "$COPY_MODE" -eq 0 && "$link_target" == "$REPO_ROOT" ]]; then
      log "Already linked: $display_dest -> $(redact_home "$REPO_ROOT")"
      return 0
    fi
    if [[ "$link_target" != "$REPO_ROOT" ]]; then
      warn "Existing symlink at $display_dest does not point to this repository ($(redact_home "$REPO_ROOT")); refusing to overwrite. Please inspect and remove it manually."
      return 1
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
      log "[dry-run] Would replace existing symlink: $display_dest"
    else
      rm "$dest"
    fi
  elif [[ -d "$dest" ]]; then
    if is_verified_skill_dir "$dest"; then
      if [[ "$COPY_MODE" -eq 1 ]]; then
        if ! is_managed_skill_dir "$dest"; then
          warn "Refusing to overwrite $display_dest: missing ownership marker '$MANAGED_MARKER'. Please verify local changes manually and remove or back up the directory before re-running --copy."
          return 1
        fi
        if [[ "$DRY_RUN" -eq 1 ]]; then
          log "[dry-run] Would refresh existing managed copy: $display_dest"
          return 0
        fi
        rm -rf "$dest"
      else
        warn "Existing directory found at $display_dest (not a symlink); refusing to overwrite. Remove it or pass --copy."
        return 0
      fi
    else
      warn "Non-matching directory exists at $display_dest; refusing to overwrite."
      return 1
    fi
  elif [[ -e "$dest" ]]; then
    warn "Existing file conflicts with $display_dest; refusing to overwrite."
    return 1
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ "$COPY_MODE" -eq 1 ]]; then
      log "[dry-run] Would copy $(redact_home "$REPO_ROOT") -> $display_dest (with $MANAGED_MARKER)"
    else
      log "[dry-run] Would symlink $display_dest -> $(redact_home "$REPO_ROOT")"
    fi
    return 0
  fi

  mkdir -p "$dest_parent"
  if [[ "$COPY_MODE" -eq 1 ]]; then
    copy_skill_tree "$REPO_ROOT" "$dest"
    write_managed_marker "$dest" "copy"
    log "Copied: $(redact_home "$REPO_ROOT") -> $display_dest (marker: $MANAGED_MARKER)"
  else
    ln -s "$REPO_ROOT" "$dest"
    log "Linked: $display_dest -> $(redact_home "$REPO_ROOT")"
  fi
}

uninstall_one() {
  local dest="$1"
  local display_dest
  display_dest="$(redact_home "$dest")"
  local resolved_dest
  resolved_dest="$(resolve_real_path "$dest")"

  if [[ "$resolved_dest" == "$REPO_ROOT" && ! -L "$dest" ]]; then
    warn "Refusing to uninstall repository root itself: $display_dest"
    return 1
  fi

  if [[ -L "$dest" ]]; then
    local link_target
    link_target="$(resolve_real_path "$dest")"
    if [[ "$link_target" != "$REPO_ROOT" ]]; then
      warn "Refusing to remove symlink $display_dest: target does not match this repository ($(redact_home "$REPO_ROOT")). Please inspect manually."
      return 1
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
      log "[dry-run] Would remove symlink: $display_dest"
    else
      rm "$dest"
      log "Removed symlink: $display_dest"
    fi
  elif [[ -d "$dest" ]]; then
    if is_managed_skill_dir "$dest"; then
      if [[ "$DRY_RUN" -eq 1 ]]; then
        log "[dry-run] Would remove managed copied skill directory: $display_dest"
      else
        rm -rf "$dest"
        log "Removed directory: $display_dest"
      fi
    elif is_verified_skill_dir "$dest"; then
      warn "Refusing to remove $display_dest: missing ownership marker '$MANAGED_MARKER'. Please verify any local modifications manually before deleting."
      return 1
    else
      warn "Directory at $display_dest does not appear to be $SKILL_NAME; skipping."
      return 1
    fi
  else
    log "Not installed: $display_dest"
  fi
}

FAILED=0
for target in "${TARGETS[@]}"; do
  if [[ "$UNINSTALL" -eq 1 ]]; then
    uninstall_one "$target" || FAILED=1
  else
    install_one "$target" || FAILED=1
  fi
done

if [[ "$FAILED" -ne 0 ]]; then
  exit 1
fi

if [[ "$UNINSTALL" -eq 0 && "$SKIP_DOCTOR" -eq 0 ]]; then
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] Would run: python3 scripts/doctor.py"
  elif command -v python3 >/dev/null 2>&1; then
    log ""
    python3 "$REPO_ROOT/scripts/doctor.py"
  else
    warn "python3 not found; skipping scripts/doctor.py."
  fi
fi
