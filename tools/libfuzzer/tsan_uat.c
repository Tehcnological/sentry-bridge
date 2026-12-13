/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* ThreadSanitizer check of the sbdecode.h contract: after one first call, sbd_decode_uat may run on several threads
 * at once (the GF(256) tables are built once, then only read). Four threads decode the
 * same blocks; any data race fails the run. Build and run: tools/libfuzzer/replay.sh
 */
#include "sbcore.h"
#include "sbdecode.h"
#include <pthread.h>
#include <string.h>

static uint8_t blk[48];

static void *work(void *arg) {
    sbd_uat r;
    int i;
    (void)arg;
    for (i = 0; i < 2000; i++) {
        sbd_decode_uat(blk, 48, &r);
        sbd_decode_uat(blk, 30, &r);
    }
    return NULL;
}

int main(void) {
    pthread_t t[4];
    sbd_uat r;
    int i;
    memset(blk, 0x11, sizeof blk);
    sbd_decode_uat(blk, 48, &r); /* the one first call */
    for (i = 0; i < 4; i++)
        if (pthread_create(&t[i], NULL, work, NULL)) return 2;
    for (i = 0; i < 4; i++) pthread_join(t[i], NULL);
    return 0;
}
