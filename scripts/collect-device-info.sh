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

echo "Collecting read-only GPU / GPU-SMMU / GPUEB inventory (no MMIO touches, no blobs pulled)..."
GPU_DIR="$OUT/gpu"
mkdir -p "$GPU_DIR"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "$OUT/live-fdt.bin" ]; then
  python3 "$SCRIPT_DIR/inspect-gpu-fdt.py" --json "$GPU_DIR/fdt-gpu-summary.json" \
    "$OUT/live-fdt.bin" > "$GPU_DIR/fdt-gpu-summary.txt" 2>&1 || true
  python3 "$SCRIPT_DIR/plan-gpu-bringup.py" --json "$GPU_DIR/gpu-bringup-plan.json" \
    "$OUT/live-fdt.bin" > "$GPU_DIR/gpu-bringup-plan.txt" 2>&1 || true
fi

# Read-only kernel runtime views that resolve facts DTS alone cannot tell us:
# - who actually claimed GIC SPI 608 (Mali PWR vs GPUEB mbox0) and SPI 616 (GPU SMMU)
# - which physical mt6316/mt6363 buck rails carry the GPU voltages and current microvolts
# - MFGPLL clock rates and Android's own GPUEB/Mali boot log sequence.
adb shell cat /proc/interrupts > "$GPU_DIR/proc-interrupts.txt" 2>&1 || true
adb shell su -c 'cat /sys/kernel/debug/regulator/regulator_summary 2>/dev/null' > "$GPU_DIR/regulator-summary.txt" 2>&1 || true
adb shell su -c 'cat /sys/kernel/debug/clk/clk_summary 2>/dev/null' > "$GPU_DIR/clk-summary.txt" 2>&1 || true
grep -iE 'mfg|gpu|pll' "$GPU_DIR/clk-summary.txt" > "$GPU_DIR/clk-summary-gpu.txt" 2>/dev/null || true
adb shell su -c 'dmesg 2>/dev/null | grep -iE "gpueb|mali|kbase|gpu_smmu|gpu-iommu|gpufreq|mfg_pll|mfgpll"' > "$GPU_DIR/dmesg-gpu.txt" 2>&1 || true

grep -iE 'gpu|vulkan|opengl|opengles|chipname|soc\.model' "$OUT/getprop.txt" > "$GPU_DIR/getprop-gpu.txt" 2>/dev/null || true
adb shell cat /proc/modules > "$GPU_DIR/proc-modules.txt" 2>&1 || true
adb shell 'ls -la /sys/module/mali_kbase/parameters/ 2>/dev/null; for f in /sys/module/mali_kbase/parameters/*; do echo "== $f"; cat "$f" 2>/dev/null; done' > "$GPU_DIR/kbase-parameters.txt" 2>&1 || true
adb shell su -c 'for f in /sys/module/mali_kbase/parameters/*; do echo "== $f"; cat "$f" 2>/dev/null; done' > "$GPU_DIR/kbase-parameters-root.txt" 2>&1 || true
adb shell 'for d in /sys/class/devfreq/*; do echo "== $d"; for f in name governor cur_freq available_frequencies available_governors; do if [ -r "$d/$f" ]; then echo "$f=$(cat "$d/$f")"; fi; done; done' > "$GPU_DIR/devfreq.txt" 2>&1 || true
adb shell 'for p in /sys/bus/platform/devices/48000000* /sys/bus/platform/devices/*mali* /sys/bus/platform/devices/*gpueb*; do if [ -d "$p" ]; then echo "== $p"; cat "$p/uevent" "$p/modalias" "$p/power/runtime_status" 2>/dev/null; fi; done' > "$GPU_DIR/platform-gpu.txt" 2>&1 || true
adb shell 'ls -la /vendor/lib64/hw/ /odm/lib64/hw/ 2>/dev/null | grep -iE "vulkan|mali|gpu"; ls /vendor/firmware/ /odm/firmware/ 2>/dev/null | grep -iE "mali|gpu|gpueb|mfg|csf"' > "$GPU_DIR/vendor-blob-paths.txt" 2>&1 || true

echo
echo "Next steps (host):"
echo "  1. Confirm getprop shows ro.product.model = OPD2601 (or your exact Pad 6 variant)."
echo "  2. Obtain stock boot.img matching the device's exact build fingerprint from its official OTA package."
echo "  3. Run: python3 scripts/apply-board-fdt.py --fdt $OUT/live-fdt.bin --stock-boot stock-boot.img --uefi-dir ../uefi-workspace"
echo "  4. GPU reference check (offline): python3 scripts/check-gpu-hardware.py --live-fdt $OUT/live-fdt.bin"
echo "  5. Review $GPU_DIR/gpu-bringup-plan.txt, regulator-summary.txt and proc-interrupts.txt before confirming any vbuck map."
echo "  6. See docs/GPU-G925.zh-CN.md before sharing $GPU_DIR/ or pursuing a G925 kernel driver."
