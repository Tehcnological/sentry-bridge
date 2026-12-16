/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* libFuzzer target for what the iOS app reads from the receiver's web server (BridgeIO.c): the
 * WebSocket handshake response, WebSocket frames, the HTTP status line, and the settings response
 * (whole, plain or gzip). Builds on Linux with two shims for Darwin-only names. The first input byte
 * picks the path (bits 0-1; bit 2 with path 3: settings); the rest is what the "receiver" sends. Build and run: tools/libfuzzer/run.sh
 */
#define _GNU_SOURCE 1
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#ifndef SO_NOSIGPIPE
#define SO_NOSIGPIPE SO_KEEPALIVE /* shortcut: Darwin-only option; SIGPIPE is ignored below instead */
#endif
/* Not every libc has arc4random_buf, and the harness never depends on the bytes being random. Renamed
   after <stdlib.h>, so a libc that does declare it sees no conflicting definition. */
static void fill_bytes(void *p, size_t n) { memset(p, 0x5A, n); }
#define arc4random_buf fill_bytes
#include "../../ios/SentryBridge/BridgeIO.c"
#include <pthread.h>
#include <signal.h>

typedef struct { const uint8_t *data; size_t size; int accept; } reply;

static int listener = -1;
static uint16_t listen_port;

static void drain(int c) {
    char sink[4096];
    while (recv(c, sink, sizeof sink, 0) > 0) {}
}

static void *drain_thread(void *arg) {
    drain(*(int *)arg);
    return NULL;
}

/* One connection: read the request, send the reply (behind a valid 101 when accept is set), then wait
   for the client to close so the reply is never cut short by a reset. */
static void *serve(void *arg) {
    reply *r = arg;
    char req[2048], head[160];
    size_t got = 0;
    int c = accept(listener, NULL, NULL);
    if (c < 0) return NULL;
    while (got < sizeof req - 1 && !memmem(req, got, "\r\n\r\n", 4)) {
        ssize_t n = recv(c, req + got, sizeof req - 1 - got, 0);
        if (n <= 0) break;
        got += (size_t)n;
    }
    req[got] = 0;
    if (r->accept) {
        const char *k = strstr(req, "Sec-WebSocket-Key: ");
        char key[64], expected[32];
        uint8_t digest[20];
        if (!k || sscanf(k + 19, "%24s", key) != 1) abort();
        strcat(key, "258EAFA5-E914-47DA-95CA-C5AB0DC85B11");
        sha1((const uint8_t *)key, strlen(key), digest);
        base64(digest, sizeof digest, expected);
        snprintf(head, sizeof head, "HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: %s\r\n\r\n", expected);
        send(c, head, strlen(head), 0);
    }
    for (size_t sent = 0; sent < r->size;) {
        ssize_t n = send(c, r->data + sent, r->size - sent, 0);
        if (n <= 0) break;
        sent += (size_t)n;
    }
    shutdown(c, SHUT_WR);
    drain(c);
    close(c);
    return NULL;
}

static void read_messages(sbio_ws *ws) {
    char error[160];
    for (int k = 0; k < 256; k++) {
        const uint8_t *msg = NULL;
        size_t length = 0;
        int r = sbio_ws_message(ws, 5, NULL, &msg, &length, error, sizeof error);
        if (r != 1) break;
        if (length > WS_MESSAGE_LIMIT || (length && !msg)) abort();
    }
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    char error[160];
    if (!size) return 0;
    int mode = data[0] & 3;
    reply r = {data + 1, size - 1, mode == 2};
    if (listener < 0) {
        struct sockaddr_in sa = {0};
        socklen_t sl = sizeof sa;
        signal(SIGPIPE, SIG_IGN);
        sa.sin_family = AF_INET; sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        listener = socket(AF_INET, SOCK_STREAM, 0);
        if (listener < 0 || bind(listener, (struct sockaddr *)&sa, sizeof sa) || listen(listener, 4) ||
            getsockname(listener, (struct sockaddr *)&sa, &sl)) abort();
        listen_port = ntohs(sa.sin_port);
    }
    if (mode == 0) { /* frames only, over a socket pair: no handshake, so this path runs fastest */
        int sv[2];
        if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv)) abort();
        fcntl(sv[1], F_SETFL, O_NONBLOCK); /* nobody reads yet: past the socket buffer, the rest is dropped */
        for (size_t sent = 0; sent < r.size;) {
            ssize_t n = send(sv[1], r.data + sent, r.size - sent, 0);
            if (n <= 0) break;
            sent += (size_t)n;
        }
        shutdown(sv[1], SHUT_WR);
        fcntl(sv[1], F_SETFL, 0);
        fcntl(sv[0], F_SETFL, O_NONBLOCK); /* as sbio_ws_open leaves it */
        pthread_t drainer; /* reads the pongs and close replies, so they never back up */
        if (pthread_create(&drainer, NULL, drain_thread, &sv[1])) abort();
        sbio_ws *ws = calloc(1, sizeof *ws);
        if (!ws) abort();
        ws->s = sv[0]; ws->first_op = -1; ws->heard = sbio_now();
        read_messages(ws);
        sbio_ws_close(ws, 0);
        pthread_join(drainer, NULL);
        close(sv[1]);
        return 0;
    }
    pthread_t server;
    if (pthread_create(&server, NULL, serve, &r)) abort();
    if (mode == 3 && (data[0] & 4)) {   /* a small body buffer, so plain and gzip bodies overflow it too */
        char body[256];
        body[0] = 0;
        int status = sbio_request_settings("127.0.0.1", listen_port, 2000, body, sizeof body, NULL, error, sizeof error);
        if ((status != -1 && (status < 100 || status > 599)) || strnlen(body, sizeof body) == sizeof body ||
            (status != 200 && body[0])) abort();
    } else if (mode == 3) {
        int status = sbio_request_status("127.0.0.1", listen_port, 2000, NULL, error, sizeof error);
        if (status != -1 && (status < 100 || status > 599)) abort();
    } else {
        sbio_ws *ws = sbio_ws_open("127.0.0.1", listen_port, "/", 2000, NULL, error, sizeof error);
        if (ws) read_messages(ws);
        sbio_ws_close(ws, 1);
    }
    pthread_join(server, NULL);
    return 0;
}
