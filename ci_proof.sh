#!/usr/bin/env bash
set -u
TURN_ASSET="${TURN_ASSET:-proof_turn.json}"
OUT_NAME="${OUT_NAME:-proof_board.mp4}"
adb install -r apk/app-debug.apk
adb shell am start -n com.medpro.assistant/.MainActivity --ez export_proof true --es turn_asset "$TURN_ASSET" --es out_name "$OUT_NAME"
# wait for the exporter's done log line (file is renamed into place only when complete)
for i in $(seq 1 120); do
  sleep 5
  if adb logcat -d -s ProofVideo:* | grep -q "done:"; then
    echo "export done"
    break
  fi
  adb logcat -d -s ProofVideo:* | tail -3
done
adb shell ls -la /sdcard/Android/data/com.medpro.assistant/files/
adb pull "/sdcard/Android/data/com.medpro.assistant/files/$OUT_NAME" "$OUT_NAME"
adb logcat -d -s ProofVideo:* > proof_log.txt || true
ls -la "$OUT_NAME"
