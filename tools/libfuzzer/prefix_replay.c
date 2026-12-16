/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* Replays every file of the given corpus directories through a libFuzzer entry point (fuzz_helpers.c) at every
 * prefix length, each in a heap buffer of exactly that size, so AddressSanitizer sees a read one past the end of
 * input wherever the input ends. Also defines sb_strict_memchr: replay.sh builds the core with
 * -Dmemchr=sb_strict_memchr, which reads all n bytes as C99 allows memchr to (C11 promises it stops at the first
 * match), so a length past the end of the data is reported even when the character is found before it.
 * Build and run: tools/libfuzzer/replay.sh
 */
#include <dirent.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);

void *sb_strict_memchr(const void *s, int c, size_t n) {
    const unsigned char *p = (const unsigned char *)s;
    const void *found = NULL;
    volatile unsigned char all = 0;
    size_t i;
    for (i = 0; i < n; i++) {
        all ^= p[i];
        if (!found && p[i] == (unsigned char)c) found = p + i;
    }
    return (void *)found;
}

int main(int argc, char **argv) {
    long files = 0, calls = 0;
    int a;
    for (a = 1; a < argc; a++) {
        DIR *d = opendir(argv[a]);
        struct dirent *e;
        if (!d) { fprintf(stderr, "cannot open %s\n", argv[a]); return 2; }
        while ((e = readdir(d))) {
            char path[4096];
            FILE *f;
            uint8_t *buf;
            long n, k;
            if (e->d_name[0] == '.') continue;
            snprintf(path, sizeof path, "%s/%s", argv[a], e->d_name);
            if (!(f = fopen(path, "rb"))) continue;
            fseek(f, 0, SEEK_END);
            n = ftell(f);
            fseek(f, 0, SEEK_SET);
            buf = (uint8_t *)malloc(n ? (size_t)n : 1);
            if (!buf || fread(buf, 1, (size_t)n, f) != (size_t)n) { fclose(f); free(buf); return 2; }
            fclose(f);
            for (k = 1; k <= n; k++) {
                uint8_t *c = (uint8_t *)malloc((size_t)k);
                memcpy(c, buf, (size_t)k);
                LLVMFuzzerTestOneInput(c, (size_t)k);
                free(c);
                calls++;
            }
            free(buf);
            files++;
        }
        closedir(d);
    }
    printf("prefix replay: %ld files, %ld calls\n", files, calls);
    return files ? 0 : 2;
}
