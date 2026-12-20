#!/system/bin/sh
# AGY Rish shim: Shizuku ADB shell privileged execution wrapper.
BASEDIR="$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd)"
DEX=""
for d in "$BASEDIR" "${PREFIX:-}/share/rish" "$BASEDIR/../../usr/share/rish" "$BASEDIR/../../usr/bin"; do
  if [ -n "$d" ] && [ -f "$d/rish_shizuku.dex" ]; then
    DEX="$d/rish_shizuku.dex"
    break
  fi
done

if [ -z "$DEX" ]; then
  echo "rish: rish_shizuku.dex not found under $BASEDIR or PREFIX" >&2
  exit 1
fi

SDK=$(/system/bin/getprop ro.build.version.sdk 2>/dev/null || echo 0)
if [ "$SDK" -ge 34 ]; then
  if [ -w "$DEX" ]; then
    chmod 400 "$DEX" 2>/dev/null
  fi
  if [ -w "$DEX" ]; then
    echo "Cannot remove the write permission of $DEX." >&2
    exit 1
  fi
fi

# Bundled with the AGY app: derive or default to its own package id.
RISH_APPLICATION_ID="${RISH_APPLICATION_ID:-${AGY_APPLICATION_ID:-}}"
if [ -z "$RISH_APPLICATION_ID" ]; then
  _AGY_FILES="$(CDPATH= cd -- "$BASEDIR/../.." 2>/dev/null && pwd)"
  _AGY_APP_DIR="${_AGY_FILES%/files}"
  RISH_APPLICATION_ID="${_AGY_APP_DIR##*/}"
  unset _AGY_FILES _AGY_APP_DIR
fi
[ -z "$RISH_APPLICATION_ID" ] && RISH_APPLICATION_ID="com.agy"
export RISH_APPLICATION_ID
exec env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process -Djava.class.path="$DEX" /system/bin --nice-name=rish rikka.shizuku.shell.ShizukuShellLoader "$@"
