#!/usr/bin/env bash
# Read-only ADB collection script for OPPO Pad 6 (OPD2601).
# Never writes partitions, never changes system properties, never installs APKs.
set -euo pipefail

OUT=${1:-opd2601-evidence-$(date +%Y%m%d-%H%M%S)}
mkdir -p "$OUT"

if ! command -v adb >/dev/null 2>&1; then
  echo "adb not found in PATH" >&2
  exit 1
fi
adb get-state >/dev/null

echo "Collecting build properties..."
adb shell getprop > "$OUT/getprop.txt" || true
{
  echo "== getprop highlights =="
  grep -E 'ro\.(product|build|soc|hardware|boot\.(hardware|serialno))' "$OUT/getprop.txt" || true
  echo "== kernel =="
  adb shell uname -a || true
} | tee "$OUT/summary.txt"

echo "Collecting /proc/iomem and /proc/cmdline..."
adb shell cat /proc/iomem > "$OUT/proc-iomem.txt" 2>&1 || true
adb shell su -c 'cat /proc/iomem' > "$OUT/proc-iomem-root.txt" 2>&1 || true
adb shell cat /proc/cmdline > "$OUT/proc-cmdline.txt" 2>&1 || true

echo "Streaming live /sys/firmware/fdt over adb exec-out (no file left on device)..."
if adb exec-out su -c 'cat /sys/firmware/fdt' > "$OUT/live-fdt.bin" 2>"$OUT/fdt-stderr.txt"; then
  :
else
  adb exec-out cat /sys/firmware/fdt > "$OUT/live-fdt.bin" 2>"$OUT/fdt-stderr.txt" || true
fi

python3 - "$OUT/live-fdt.bin" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
data = p.read_bytes() if p.exists() else b''
if len(data) < 40 or data[:4] != b'\xd0\x0d\xfe\xed':
    p.unlink(missing_ok=True)
    print('WARNING: could not read raw FDT (adbd lacks permission and su is unavailable).')
    print('  On a userdebug/eng build or rooted device run: adb exec-out su -c "cat /sys/firmware/fdt" > live.dtb')
    raise SystemExit(0)
print(f'Saved {p} ({len(data)} bytes, valid FDT header)')
PY

echo
echo "Next steps (host):"
echo "  1. Confirm getprop shows ro.product.model = OPD2601 (or your exact Pad 6 variant)."
echo "  2. Obtain stock boot.img matching the device's exact build fingerprint from its official OTA package."
echo "  3. Run: python3 scripts/apply-board-fdt.py --fdt $OUT/live-fdt.bin --stock-boot stock-boot.img --uefi-dir ../uefi-workspace"
