#!/usr/bin/env sh
set -eu

REPO="${SEU_RESERVE_REPO:-MuZiJin701/seu-lecture-reserve-http}"
INSTALL_DIR="${SEU_RESERVE_INSTALL_DIR:-$HOME/.local/share/seu-reserve}"
BIN_DIR="${SEU_RESERVE_BIN_DIR:-$HOME/.local/bin}"
LOCAL_ARCHIVE="${SEU_RESERVE_ARCHIVE:-}"
NO_MODIFY_PATH="${SEU_RESERVE_NO_MODIFY_PATH:-0}"

OS_RAW="$(uname -s)"
case "$OS_RAW" in
  Linux) OS="linux" ;;
  Darwin) OS="macos" ;;
  *)
    echo "Error: Unsupported OS '$OS_RAW'." >&2
    exit 1
    ;;
esac

ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64|amd64) ARCH="x86_64" ;;
  arm64|aarch64) ARCH="arm64" ;;
  *)
    echo "Error: Unsupported architecture '$ARCH_RAW'." >&2
    exit 1
    ;;
esac

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

if [ -n "$LOCAL_ARCHIVE" ]; then
  ARCHIVE_PATH="$LOCAL_ARCHIVE"
else
  API_URL="https://api.github.com/repos/$REPO/releases/latest"
  RELEASE_JSON="$TMP_DIR/release.json"
  echo "Fetching latest release metadata from $REPO..."
  curl -fsSL "$API_URL" -o "$RELEASE_JSON"

  ASSET_URL="$(grep -Eo "https://[^\"]+-${OS}-${ARCH}\.tar\.gz" "$RELEASE_JSON" | head -n 1 || true)"
  SUMS_URL="$(grep -Eo 'https://[^"]+/SHA256SUMS\.txt' "$RELEASE_JSON" | head -n 1 || true)"
  if [ -z "$ASSET_URL" ]; then
    echo "Error: Could not find a release asset for ${OS}-${ARCH} in $REPO." >&2
    exit 1
  fi
  if [ -z "$SUMS_URL" ]; then
    echo "Error: Could not find SHA256SUMS.txt in latest release of $REPO." >&2
    exit 1
  fi

  ARCHIVE_PATH="$TMP_DIR/seu-reserve.tar.gz"
  SUMS_PATH="$TMP_DIR/SHA256SUMS.txt"
  echo "Downloading $ASSET_URL..."
  curl -fsSL "$ASSET_URL" -o "$ARCHIVE_PATH"
  curl -fsSL "$SUMS_URL" -o "$SUMS_PATH"

  ASSET_NAME="${ASSET_URL##*/}"
  EXPECTED_HASH="$(awk -v target="$ASSET_NAME" '$2 == target || $2 == "*" target { print $1; exit }' "$SUMS_PATH" | tr '[:upper:]' '[:lower:]')"
  if [ -z "$EXPECTED_HASH" ]; then
    echo "Error: Checksum entry for '$ASSET_NAME' not found in SHA256SUMS.txt." >&2
    exit 1
  fi

  if command -v sha256sum >/dev/null 2>&1; then
    ACTUAL_HASH="$(sha256sum "$ARCHIVE_PATH" | awk '{print $1}' | tr '[:upper:]' '[:lower:]')"
  elif command -v shasum >/dev/null 2>&1; then
    ACTUAL_HASH="$(shasum -a 256 "$ARCHIVE_PATH" | awk '{print $1}' | tr '[:upper:]' '[:lower:]')"
  else
    echo "Error: Neither sha256sum nor shasum is available to verify archive checksum." >&2
    exit 1
  fi

  if [ "$ACTUAL_HASH" != "$EXPECTED_HASH" ]; then
    echo "Error: SHA256 verification failed for $ASSET_NAME (expected $EXPECTED_HASH, got $ACTUAL_HASH)." >&2
    exit 1
  fi
  echo "Verified SHA256 checksum."
fi

UNPACK_DIR="$TMP_DIR/unpacked"
mkdir -p "$UNPACK_DIR"
tar -xzf "$ARCHIVE_PATH" -C "$UNPACK_DIR"
if [ ! -f "$UNPACK_DIR/seu-reserve" ]; then
  echo "Error: Archive verification failed: seu-reserve executable not found." >&2
  exit 1
fi

# Installed binaries use ~/.seu-reserve instead of portable data/ inside the bin directory.
rm -rf "$UNPACK_DIR/data"

rm -rf "$UNPACK_DIR/data"

PARENT_DIR="$(dirname "$INSTALL_DIR")"
mkdir -p "$PARENT_DIR" "$BIN_DIR"

BACKUP_DIR=""
if [ -e "$INSTALL_DIR" ]; then
  if [ ! -d "$INSTALL_DIR" ]; then
    echo "Error: Install path '$INSTALL_DIR' exists and is not a directory." >&2
    exit 1
  fi
  for entry in "$INSTALL_DIR"/* "$INSTALL_DIR"/.*; do
    [ -e "$entry" ] || [ -L "$entry" ] || continue
    base="$(basename "$entry")"
    case "$base" in
      .|..|seu-reserve|_internal|.seu-reserve-install) ;;
      *)
        echo "Error: Refusing to overwrite non-empty directory '$INSTALL_DIR' containing unrelated entry '$base'. Use a dedicated subdirectory." >&2
        exit 1
        ;;
    esac
  done
  BACKUP_DIR="${INSTALL_DIR}.bak.$$"
  rm -rf "$BACKUP_DIR"
  if ! mv "$INSTALL_DIR" "$BACKUP_DIR"; then
    echo "Error: Failed to move existing installation '$INSTALL_DIR' (stop running seu-reserve processes and retry)." >&2
    exit 1
  fi
fi

restore_backup() {
  rm -rf "$INSTALL_DIR"
  if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
    mv "$BACKUP_DIR" "$INSTALL_DIR" >/dev/null 2>&1 || true
  fi
}

if ! mkdir -p "$INSTALL_DIR" || ! cp -R "$UNPACK_DIR"/. "$INSTALL_DIR"/; then
  restore_backup
  echo "Error: Failed to install into '$INSTALL_DIR'." >&2
  exit 1
fi
if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
  rm -rf "$BACKUP_DIR"
fi
[ -f "$INSTALL_DIR/.seu-reserve-install" ] || printf '%s\n' "seu-reserve" > "$INSTALL_DIR/.seu-reserve-install"
chmod +x "$INSTALL_DIR/seu-reserve"

ln -sf "$INSTALL_DIR/seu-reserve" "$BIN_DIR/seu-reserve"

if [ "$NO_MODIFY_PATH" != "1" ]; then
  case ":${PATH}:" in
    *":${BIN_DIR}:"*) ;;
    *)
      echo "Note: Add '$BIN_DIR' to your PATH (e.g., export PATH=\"$BIN_DIR:\$PATH\")."
      ;;
  esac
fi

echo "Installed seu-reserve successfully! Run: $BIN_DIR/seu-reserve --version"
