#!/bin/bash
# Build the modified hand server (dex1_1_gripper_server) on a new PC. Once per PC.
#
#   bash scripts/teleop/dex1_server/setup_pc.sh [work dir]     # default ~/g1-teleop-console/dex1
#
# git clone the official dex1_1_service and unitree_sdk2 into the work dir (skipped if present), then build the modified server with build.sh.
# Output is <work dir>/dex1_port_mapped/bin/dex1_1_gripper_server, where the launcher, teleop and gripper_check.py look.
# The box's USB devices (/dev/rcom_ch1, ch2) and the ch343 driver must be set up separately (see README.md).
# Verified with dex1_1_service ced3216. Other PCs and versions are untested.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
W="${1:-$HOME/g1-teleop-console/dex1}"
mkdir -p "$W"
cd "$W"
[ -d dex1_1_service ] || git clone -q https://github.com/unitreerobotics/dex1_1_service
[ -d unitree_sdk2 ]   || git clone -q https://github.com/unitreerobotics/unitree_sdk2
git -C dex1_1_service log --oneline -1
git -C unitree_sdk2 log --oneline -1
bash "$HERE/build.sh" "$W"
ls -l "$W/dex1_port_mapped/bin/dex1_1_gripper_server"
echo "Next (from the repository root, with G1TC_PY exported): \$G1TC_PY scripts/teleop/gripper_check.py inspect --side both --iface <iface>"
