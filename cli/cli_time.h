/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* Wall-clock helpers shared by the command-line tools. The core itself takes no clock (sbcore.h). Include
 * after <windows.h> or, on POSIX, <time.h> with _POSIX_C_SOURCE defined. */
#ifndef CLI_TIME_H
#define CLI_TIME_H

#include <stdio.h>

/* The BaseStation date and time fields, local time: "yyyy/mm/dd,HH:MM:SS.mmm" */
static inline void sbs_when(char *out, size_t cap) {
#ifdef _WIN32
    SYSTEMTIME st;
    GetLocalTime(&st);
    snprintf(out, cap, "%04u/%02u/%02u,%02u:%02u:%02u.%03u", st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute,
             st.wSecond, st.wMilliseconds);
#else
    struct timespec ts;
    struct tm lt;
    clock_gettime(CLOCK_REALTIME, &ts);
    localtime_r(&ts.tv_sec, &lt);
    snprintf(out, cap, "%04d/%02d/%02d,%02d:%02d:%02d.%03ld", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday,
             lt.tm_hour, lt.tm_min, lt.tm_sec, ts.tv_nsec / 1000000L);
#endif
}

/* Unix time in seconds, with the fraction (aircraft.json "now", as bridge.py's time.time()) */
static inline double wall_now(void) {
#ifdef _WIN32
    FILETIME ft;
    ULARGE_INTEGER u;
    GetSystemTimeAsFileTime(&ft);
    u.LowPart = ft.dwLowDateTime;
    u.HighPart = ft.dwHighDateTime;
    return (double)(u.QuadPart - 116444736000000000ULL) / 1e7;
#else
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
#endif
}

#endif
