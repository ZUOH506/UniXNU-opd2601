#!/usr/bin/env python3
"""Prepare a UniXNU framework checkout for OPPO Pad 6 Linux arm64e kernel builds.

Applies, idempotently and only when they apply cleanly:
  * device patches/framework/prepare-xnu-source.patch  -> framework repo
  * device patches/framework/linux-arm64e-build.patch  -> framework repo
  * device patches/xnu-prelink/reference-sections.patch -> framework kits/XnuPrelink submodule

With --install-shims (root, Linux only) it also installs the XNU host tool shims
(xcrun/plutil/codesign in /usr/bin, CLT wrappers inside UNIXNU_TOOLCHAIN, and
non-destructive ditto/sw_vers shims in /usr/local/bin). It never modifies
/usr/sbin/sysctl and never flashes or runs fastboot/adb.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

DEVICE = Path(__file__).resolve().parents[1]


def run(cmd, cwd=None, check=True):
    return subprocess.run(cmd, cwd=cwd, check=check, text=True, capture_output=True)


def apply_idempotent(repo: Path, patch: Path) -> str:
    patch = patch.resolve()
    if not patch.is_file():
        raise SystemExit(f"patch missing: {patch}")
    if not (repo / ".git").exists():
        raise SystemExit(f"git repository not found: {repo}")
    fwd = run(["git", "apply", "--check", str(patch)], cwd=repo, check=False)
    if fwd.returncode == 0:
        run(["git", "apply", str(patch)], cwd=repo)
        return f"applied {patch.name}"
    rev = run(["git", "apply", "--reverse", "--check", str(patch)], cwd=repo, check=False)
    if rev.returncode == 0:
        return f"already applied {patch.name}"
    raise SystemExit(f"neither applies nor is already applied: {patch.name} on {repo}")


def install_shims(framework: Path, toolchain: Path) -> None:
    if os.geteuid() != 0:
        raise SystemExit("--install-shims requires root (or run it via sudo)")
    clt = toolchain / "CommandLineTools/usr"
    xct = toolchain / "XcodeDefault.xctoolchain/usr"
    clt_bin, xct_bin = clt / "bin", xct / "bin"
    for d in (clt_bin, xct_bin):
        if not d.is_dir():
            raise SystemExit(f"toolchain directory missing: {d}")
    linux_src = framework / "scripts/linux"
    for name in ("clang", "clang++", "cc", "install", "gm4"):
        shutil.copyfile(linux_src / name, clt_bin / name)
        (clt_bin / name).chmod(0o755)
    for name in ("xcrun", "plutil", "codesign"):
        shutil.copyfile(linux_src / name, Path("/usr/bin") / name)
        (Path("/usr/bin") / name).chmod(0o755)
    for name in ("ditto", "sw_vers"):
        shutil.copyfile(DEVICE / "scripts/linux" / name, Path("/usr/local/bin") / name)
        (Path("/usr/local/bin") / name).chmod(0o755)
    print(f"shims installed: CLT={clt_bin}, /usr/bin/xcrun|plutil|codesign, /usr/local/bin/ditto|sw_vers")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--framework", type=Path, required=True, help="UniXNU framework checkout at pinned revision")
    parser.add_argument("--install-shims", action="store_true", help="also install host shims (root)")
    parser.add_argument("--toolchain", type=Path,
                        default=Path(os.environ.get("UNIXNU_TOOLCHAIN", "/opt/unixnu-linux")))
    args = parser.parse_args()
    fw = args.framework.resolve()

    # Ensure XnuPrelink submodule is checked out before patching it.
    xp = fw / "kits/XnuPrelink"
    if not (xp / ".git").exists() and not (xp / "emit_prelink.py").is_file():
        run(["git", "submodule", "update", "--init", "--depth", "1", "kits/XnuPrelink"], cwd=fw)

    for patch in (DEVICE / "patches/framework/prepare-xnu-source.patch",
                  DEVICE / "patches/framework/linux-arm64e-build.patch"):
        print(apply_idempotent(fw, patch))
    print(apply_idempotent(xp, DEVICE / "patches/xnu-prelink/reference-sections.patch"))

    # setup-toolchain.py looks for llvm-ptrauth-null-values.patch beside itself (HERE).
    llvm_patch = DEVICE / "patches/llvm/llvm-ptrauth-null-values.patch"
    target_patch = fw / "scripts/linux/llvm-ptrauth-null-values.patch"
    target_patch.write_bytes(llvm_patch.read_bytes())
    print(f"staged {target_patch.relative_to(fw)} for setup-toolchain.py")

    if args.install_shims:
        install_shims(fw, args.toolchain.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
