#!/usr/bin/env bash
set -u
adb install -r apk/app-debug.apk
adb shell am start -n com.medpro.assistant/.MainActivity --ez export_proof true
for i in $(seq 1 90); do
  sleep 5
  if adb shell test -f /sdcard/Android/data/com.medpro.assistant/files/proof_board.mp4; then
    size=$(adb shell stat -c %s /sdcard/Android/data/com.medpro.assistant/files/proof_board.mp4 | tr -d '\r')
    echo "proof file size: $size"
    if [ "${size:-0}" -gt 100000 ] 2>/dev/null; then break; fi
  fi
  adb logcat -d -s ProofVideo:* | tail -5
done
adb pull /sdcard/Android/data/com.medpro.assistant/files/proof_board.mp4 proof_board.mp4
adb logcat -d -s ProofVideo:* > proof_log.txt || true
ls -la proof_board.mp4
