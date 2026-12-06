#!/bin/bash
# Build the Dex1-1 hand server (dex1_1_gripper_server) from the official dex1_1_service and this folder's main.cpp.
#
#   bash scripts/teleop/dex1_server/build.sh [work dir]      # default ~/g1-teleop-console/dex1 (needs dex1_1_service and unitree_sdk2)
#
# - Output is <work dir>/dex1_port_mapped/bin/dex1_1_gripper_server (where teleop, the launcher and gripper_check.py look).
#   If dex1_port_mapped is missing it is copied from dex1_1_service. Otherwise only main.cpp is replaced and the previous binary is kept with a timestamp.
# - The build goes in build_g1tc/ (the existing build/ is not used).
# - The speed limit (kMaxDq) defaults to the official 2.0 rad/s. To raise it, pass an environment variable, e.g. G1TC_DEX1_MAX_DQ=5.5 bash build.sh.
# - Do not rebuild while the hand server is running (stop the launcher's step 2 and teleop first).
# - Details (changes from the official code, the speed limit) are in README.md and main.cpp.diff in this folder.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
W="${1:-$HOME/g1-teleop-console/dex1}"
SDK="$W/unitree_sdk2"
MAX_DQ="${G1TC_DEX1_MAX_DQ:-2.0}"
case "$MAX_DQ" in *[!0-9.]*|"") echo "NG: G1TC_DEX1_MAX_DQ must be a number (rad/s): $MAX_DQ"; exit 1;; esac
ARCH=$(uname -m)
OUT="$W/dex1_port_mapped"

[ -d "$W/dex1_1_service" ] || { echo "NG: $W/dex1_1_service not found (git clone the official repo first)"; exit 1; }
[ -d "$SDK/include" ] || { echo "NG: $SDK not found (place unitree_sdk2 there)"; exit 1; }
for p in /proc/[0-9]*; do
  case "$(cat "$p/comm" 2>/dev/null)" in
    dex1_1_gripper*) echo "NG: hand server is running (PID ${p#/proc/}). Stop the launcher step 2 and teleop first"; exit 1;;
  esac
done

if [ ! -d "$OUT" ]; then
  cp -r "$W/dex1_1_service" "$OUT"
  echo "Copied dex1_1_service to $OUT"
fi
if [ -f "$OUT/bin/dex1_1_gripper_server" ]; then
  cp -p "$OUT/bin/dex1_1_gripper_server" "$OUT/bin/dex1_1_gripper_server.$(date +%Y%m%d_%H%M%S).bak"
fi
cp "$HERE/main.cpp" "$OUT/main.cpp"

rm -rf "$OUT/build_g1tc"
cmake -S "$OUT" -B "$OUT/build_g1tc" \
  -DCMAKE_CXX_FLAGS="-DG1TC_DEX1_MAX_DQ=${MAX_DQ}f -I$SDK/include -I$SDK/thirdparty/include -I$SDK/thirdparty/include/ddscxx" \
  -DCMAKE_EXE_LINKER_FLAGS="-L$SDK/lib/$ARCH -L$SDK/thirdparty/lib/$ARCH -Wl,-rpath,$SDK/thirdparty/lib/$ARCH -Wl,-rpath,$SDK/lib/$ARCH" \
  >/dev/null
if ! make -C "$OUT/build_g1tc" -j4 dex1_1_gripper_server > "$OUT/build_g1tc/make.log" 2>&1; then
  grep -E -i -e ' error|\*\*\*' "$OUT/build_g1tc/make.log" | head -10
  echo "NG: build failed (the previous binary is untouched; full log: $OUT/build_g1tc/make.log)"
  exit 1
fi
ls -l "$OUT/bin/dex1_1_gripper_server"
grep -n "kMaxDq = " "$OUT/main.cpp"
echo "OK: rebuilt. To test detection only: DEX1_DETECT_ONLY=1 $OUT/bin/dex1_1_gripper_server -n lo"
