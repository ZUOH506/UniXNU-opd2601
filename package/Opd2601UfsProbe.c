// SPDX-License-Identifier: BSD-3-Clause
/*
 * OPPO Pad 6 (MT6991Z) OPT-IN, READ-ONLY UFSHCI register probe.
 *
 * Safety invariants:
 *   1. Never writes ANY MMIO register (no HCE, no DME, no UTP, no doorbell, no reset).
 *   2. Never issues SCSI/UIC commands and never touches flash sectors.
 *   3. Runs ONLY when kernel boot-arg `opd2601-ufs-probe=1` is explicitly passed.
 *      Default kernel_args in board.toml do NOT contain it.
 *   4. Uses ml_io_map and kprintf through weak imports and guards them before use.
 *
 * UFSHCI register offsets (JEDEC UFSHCI / MediaTek UFS):
 *   CAP 0x00, VER 0x08, AHIT 0x18, IS 0x20, IE 0x24, HCS 0x30, HCE 0x34, BA 0x50, BAU 0x54.
 */
#include <stdint.h>

extern void *ml_io_map(uint64_t phys, uint32_t size) __attribute__((weak_import));
extern void kprintf(const char *fmt, ...) __attribute__((weak_import));
extern int PE_parse_boot_argn(const char *name, void *arg, int length) __attribute__((weak_import));

#define OPD2601_UFS_HCI_PA 0x16810000ULL

static uint32_t ufs_read32(volatile const uint8_t *base, uint32_t offset)
{
    return *(volatile const uint32_t *)(base + offset);
}

void opd2601_ufs_probe_boot(void)
{
    int enable = 0;
    if (&PE_parse_boot_argn == 0 || &kprintf == 0 || &ml_io_map == 0) {
        return;
    }
    if (!PE_parse_boot_argn("opd2601-ufs-probe", &enable, (int)sizeof(enable)) || enable != 1) {
        return;
    }

    volatile const uint8_t *hci = (volatile const uint8_t *)ml_io_map(OPD2601_UFS_HCI_PA, 0x1000u);
    if (hci == 0) {
        kprintf("OPD2601-UFS: ml_io_map(0x16810000) failed\n");
        return;
    }

    uint32_t cap = ufs_read32(hci, 0x00);
    uint32_t ver = ufs_read32(hci, 0x08);
    uint32_t ahit = ufs_read32(hci, 0x18);
    uint32_t isr = ufs_read32(hci, 0x20);
    uint32_t ie = ufs_read32(hci, 0x24);
    uint32_t hcs = ufs_read32(hci, 0x30);
    uint32_t hce = ufs_read32(hci, 0x34);
    uint32_t ba = ufs_read32(hci, 0x50);
    uint32_t bau = ufs_read32(hci, 0x54);

    /* HCS bit0 = DEV_INIT, bit2 = UTP transfer ready, bit4 = UIC ready (informational only). */
    kprintf("OPD2601-UFS: read-only MMIO snapshot at 0x16810000 (zero register writes)\n");
    kprintf("OPD2601-UFS: CAP=%08x VER=%08x AHIT=%08x\n", cap, ver, ahit);
    kprintf("OPD2601-UFS: HCS=%08x HCE=%08x IS=%08x IE=%08x BA=%08x:%08x\n",
            hcs, hce, isr, ie, bau, ba);
    kprintf("OPD2601-UFS: HCE.ENABLE=%u HCS.UTRDY=%u HCS.ULSDY=%u (link state informational)\n",
            (hce & 1u), ((hcs >> 2) & 1u), ((hcs >> 4) & 1u));
}
