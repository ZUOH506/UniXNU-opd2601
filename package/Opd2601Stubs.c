// SPDX-License-Identifier: BSD-3-Clause
/*
 * OPPO Pad 6 (MT6991): definitions for weak hooks referenced by the sheng iPadOS 27
 * bring-up patches (zzzz-sheng-ipados27-bringup.patch, source-storage-runtime.patch).
 * The board uses no native UFS persistent store and no sheng boot-log/pmgr archives.
 */
#include <stdint.h>

volatile uint32_t boot_log_rounds;

unsigned native_ufs_store_mode(void);
int native_ufs_store_open(uint64_t blocks, uint64_t *first, const char **why);
unsigned native_ufs_store_gpt_check(void);
int native_ufs_store_read(uint64_t block, uint32_t count, void *data);
int native_ufs_store_write(uint64_t block, uint32_t count, const void *data);
int native_ufs_store_sync(void);
int sheng_boot_watchdog_policy(void *process, uint64_t scratch);

int native_ufs_store_read(uint64_t block, uint32_t count, void *data)
{
    (void)block; (void)count; (void)data;
    return 0;
}

int native_ufs_store_write(uint64_t block, uint32_t count, const void *data)
{
    (void)block; (void)count; (void)data;
    return 0;
}

int native_ufs_store_sync(void)
{
    return 0;
}

int sheng_boot_watchdog_policy(void *process, uint64_t scratch)
{
    (void)process; (void)scratch;
    return 0;
}

unsigned native_ufs_store_mode(void)
{
    return 0;
}

int native_ufs_store_open(uint64_t blocks, uint64_t *first, const char **why)
{
    (void)blocks; (void)first;
    if (why) *why = "OPD2601: no persistent UFS store configured in stage 1";
    return 0;
}

unsigned native_ufs_store_gpt_check(void)
{
    return 0;
}

/*
 * bsd_init.c references native_source_storage_start() via weak_import, but static
 * ld64 kernel links still require weak-imported symbols to resolve. Stage 1 leaves
 * CONFIG_XNU_SOURCE_STORAGE unset, so provide an intentional no-op definition.
 */
void native_source_storage_start(void)
{
}
