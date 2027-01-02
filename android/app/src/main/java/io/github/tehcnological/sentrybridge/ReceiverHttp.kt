package io.github.tehcnological.sentrybridge

import android.net.Network
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.Locale
import java.util.zip.GZIPInputStream

/**
 * Bounded raw-TCP HTTP/1.1 client for user-configured local receiver IPv4 addresses.
 *
 * Android's network_security_config.xml keeps a default-deny cleartext policy globally so
 * WebView, HttpURLConnection, redirects, and arbitrary/public hosts cannot use plain HTTP.
 * Receiver tools use this client solely for strictly validated literal private, link-local,
 * or loopback IPv4 addresses without DNS resolution and without following redirects.
 */
object ReceiverHttp {
    const val MAX_HEADER_BYTES = 32 * 1024
    const val MAX_HEADERS = 128
    const val MAX_PATH_LENGTH = 2048
    const val MAX_BODY_BYTES = 32 * 1024 * 1024
    private const val GZIP_WIRE_OVERHEAD = 64 * 1024L
    private const val MAX_TIMEOUT_MS = 60_000
    private val ALLOWED_METHODS = setOf("GET", "POST", "PUT", "HEAD")
    private val FORBIDDEN_CALLER_HEADERS = setOf(
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "proxy-connection",
        "keep-alive",
        "upgrade",
    )

    data class Response(
        val statusCode: Int,
        val headers: Map<String, List<String>>,
        val body: ByteArray,
    )

    data class StreamResult(
        val statusCode: Int,
        val bytes: Int,
        val truncated: Boolean,
    )

    /**
     * Parse a literal canonical dotted-quad IPv4 address strictly within private (RFC 1918),
     * link-local (RFC 3927), or loopback ranges without triggering DNS resolution.
     */
    fun parsePrivateIpv4(host: String): Inet4Address {
        val parts = host.split('.')
        require(parts.size == 4) { "Receiver HTTP requires a private, link-local, or loopback IPv4 address." }
        val octets = IntArray(4) { i ->
            val p = parts[i]
            require(p.isNotEmpty() && p.length <= 3 && p.all { it in '0'..'9' } && (p.length == 1 || p[0] != '0')) {
                "Receiver HTTP requires a private, link-local, or loopback IPv4 address."
            }
            val value = p.toInt()
            require(value in 0..255) { "Receiver HTTP requires a private, link-local, or loopback IPv4 address." }
            value
        }
        val b0 = octets[0]
        val b1 = octets[1]
        val allowed = b0 == 127 ||
            b0 == 10 ||
            (b0 == 172 && b1 in 16..31) ||
            (b0 == 192 && b1 == 168) ||
            (b0 == 169 && b1 == 254)
        require(allowed) { "Receiver HTTP requires a private, link-local, or loopback IPv4 address." }
        return InetAddress.getByAddress(ByteArray(4) { octets[it].toByte() }) as Inet4Address
    }

    /** Send a bounded HTTP/1.1 request to a validated local receiver IPv4 address and buffer the decoded 2xx body. */
    @JvmOverloads
    fun request(
        network: Network?,
        host: String,
        port: Int,
        method: String,
        path: String,
        headers: Map<String, String> = emptyMap(),
        body: ByteArray? = null,
        connectTimeoutMs: Int = 3000,
        readTimeoutMs: Int = 5000,
        maxBodyBytes: Int = 2 * 1024 * 1024,
        onProgress: () -> Unit = {},
    ): Response {
        require(maxBodyBytes in 0..MAX_BODY_BYTES) { "Invalid receiver response size limit." }
        return execute(
            network = network,
            host = host,
            port = port,
            method = method,
            path = path,
            headers = headers,
            body = body,
            connectTimeoutMs = connectTimeoutMs,
            readTimeoutMs = readTimeoutMs,
            onProgress = onProgress,
        ) { statusCode, responseHeaders, isChunked, contentLength, isGzip, bufferedInput ->
            if (statusCode !in 200..299 || method == "HEAD" || statusCode == 204 || statusCode == 304) {
                return@execute Response(statusCode, responseHeaders, ByteArray(0))
            }
            if (!isGzip && contentLength != null) {
                require(contentLength <= maxBodyBytes.toLong()) { "Receiver response exceeds the selected size limit." }
            }
            val decoded = openDecodedStream(
                bufferedInput = bufferedInput,
                isChunked = isChunked,
                contentLength = contentLength,
                isGzip = isGzip,
                limit = maxBodyBytes,
            )
            val data = decoded.use { source ->
                val out = ByteArrayOutputStream()
                val buffer = ByteArray(minOf(65536, maxBodyBytes + 1))
                while (true) {
                    val toRead = minOf(buffer.size, maxBodyBytes - out.size() + 1)
                    val n = source.read(buffer, 0, toRead)
                    onProgress()
                    if (n < 0) break
                    require(out.size() + n <= maxBodyBytes) { "Receiver response exceeds the selected size limit." }
                    out.write(buffer, 0, n)
                }
                out.toByteArray()
            }
            Response(statusCode, responseHeaders, data)
        }
    }

    /** Stream a 2xx HTTP/1.1 response body from a validated local receiver IPv4 address up to limit bytes. */
    @JvmOverloads
    fun streamTo(
        network: Network?,
        host: String,
        port: Int,
        path: String,
        output: OutputStream,
        limit: Int,
        headers: Map<String, String> = emptyMap(),
        connectTimeoutMs: Int = 3000,
        readTimeoutMs: Int = 10000,
        onProgress: () -> Unit = {},
    ): StreamResult {
        require(limit in 0..MAX_BODY_BYTES) { "Invalid receiver response size limit." }
        return execute(
            network = network,
            host = host,
            port = port,
            method = "GET",
            path = path,
            headers = headers,
            body = null,
            connectTimeoutMs = connectTimeoutMs,
            readTimeoutMs = readTimeoutMs,
            onProgress = onProgress,
        ) { statusCode, _, isChunked, contentLength, isGzip, bufferedInput ->
            if (statusCode !in 200..299 || statusCode == 204 || statusCode == 304) {
                return@execute StreamResult(statusCode, 0, false)
            }
            val decoded = openDecodedStream(
                bufferedInput = bufferedInput,
                isChunked = isChunked,
                contentLength = contentLength,
                isGzip = isGzip,
                limit = limit,
            )
            var size = 0
            var truncated = false
            decoded.use { source ->
                val buffer = ByteArray(65536)
                while (true) {
                    val count = source.read(buffer, 0, minOf(buffer.size, limit - size + 1))
                    onProgress()
                    if (count < 0) break
                    val written = minOf(count, limit - size)
                    if (written > 0) {
                        output.write(buffer, 0, written)
                        size += written
                    }
                    if (count > written) {
                        truncated = true
                        break
                    }
                }
            }
            StreamResult(statusCode, size, truncated)
        }
    }

    private fun <T> execute(
        network: Network?,
        host: String,
        port: Int,
        method: String,
        path: String,
        headers: Map<String, String>,
        body: ByteArray?,
        connectTimeoutMs: Int,
        readTimeoutMs: Int,
        onProgress: () -> Unit,
        onResponse: (
            statusCode: Int,
            responseHeaders: Map<String, List<String>>,
            isChunked: Boolean,
            contentLength: Long?,
            isGzip: Boolean,
            bufferedInput: BufferedInputStream,
        ) -> T,
    ): T {
        onProgress()
        val address = parsePrivateIpv4(host)
        require(port in 1..65535) { "Invalid receiver HTTP port." }
        validateMethod(method)
        validatePath(path)
        for ((name, value) in headers) validateHeader(name, value)
        require(connectTimeoutMs in 1..MAX_TIMEOUT_MS) { "Invalid connect timeout." }
        require(readTimeoutMs in 1..MAX_TIMEOUT_MS) { "Invalid read timeout." }

        val canonicalHost = address.hostAddress!!
        val hostHeader = if (port == 80) canonicalHost else "$canonicalHost:$port"
        val requestHead = StringBuilder(256)
        requestHead.append(method).append(' ').append(path).append(" HTTP/1.1\r\n")
        requestHead.append("Host: ").append(hostHeader).append("\r\n")
        requestHead.append("Connection: close\r\n")
        for ((name, value) in headers) {
            requestHead.append(name).append(": ").append(value).append("\r\n")
        }
        if (body != null) {
            requestHead.append("Content-Length: ").append(body.size).append("\r\n")
        } else if (method == "POST" || method == "PUT") {
            requestHead.append("Content-Length: 0\r\n")
        }
        requestHead.append("\r\n")
        val headBytes = requestHead.toString().toByteArray(Charsets.US_ASCII)

        Socket().use { socket ->
            network?.bindSocket(socket)
            socket.connect(InetSocketAddress(address, port), connectTimeoutMs)
            onProgress()
            socket.soTimeout = readTimeoutMs
            val out = socket.getOutputStream()
            out.write(headBytes)
            if (body != null && body.isNotEmpty()) {
                out.write(body)
            }
            out.flush()

            val bufferedInput = BufferedInputStream(socket.getInputStream(), 8192)
            val headerDeadlineNs = System.nanoTime() + readTimeoutMs.toLong() * 1_000_000L
            val headerBudget = intArrayOf(MAX_HEADER_BYTES)
            val statusLine = readHeaderLine(socket, bufferedInput, headerBudget, headerDeadlineNs, onProgress)
            val statusCode = parseStatusCode(statusLine)

            val responseHeaders = LinkedHashMap<String, MutableList<String>>()
            var headerCount = 0
            while (true) {
                val line = readHeaderLine(socket, bufferedInput, headerBudget, headerDeadlineNs, onProgress)
                if (line.isEmpty()) break
                headerCount++
                if (headerCount > MAX_HEADERS) throw IOException("Too many HTTP response headers.")
                if (line[0] == ' ' || line[0] == '\t') throw IOException("Unsupported folded HTTP response header.")
                val colon = line.indexOf(':')
                if (colon <= 0) throw IOException("Malformed HTTP response header.")
                val rawName = line.substring(0, colon)
                if (!rawName.all { isTokenChar(it) }) throw IOException("Malformed HTTP response header name.")
                val name = rawName.lowercase(Locale.ROOT)
                val value = line.substring(colon + 1).trim { it == ' ' || it == '\t' }
                responseHeaders.getOrPut(name) { ArrayList() }.add(value)
            }
            socket.soTimeout = readTimeoutMs

            val hasTeHeader = responseHeaders.containsKey("transfer-encoding")
            val teValues = responseHeaders["transfer-encoding"].orEmpty()
                .flatMap { it.split(',') }
                .map { it.trim().lowercase(Locale.ROOT) }
                .filter { it.isNotEmpty() }
            val clValues = responseHeaders["content-length"].orEmpty()
                .flatMap { it.split(',') }
                .map { it.trim() }

            if (hasTeHeader && clValues.isNotEmpty()) {
                throw IOException("HTTP response has both Transfer-Encoding and Content-Length.")
            }
            val isChunked = when {
                !hasTeHeader -> false
                teValues.size == 1 && teValues[0] == "chunked" -> true
                else -> throw IOException("Unsupported HTTP Transfer-Encoding.")
            }
            val contentLength: Long? = if (clValues.isEmpty()) {
                null
            } else {
                val parsed = clValues.map { raw ->
                    if (raw.isEmpty() || !raw.all { it in '0'..'9' }) {
                        throw IOException("Invalid HTTP Content-Length header.")
                    }
                    raw.toLongOrNull() ?: throw IOException("Invalid HTTP Content-Length header.")
                }
                if (parsed.distinct().size != 1) {
                    throw IOException("Conflicting HTTP Content-Length headers.")
                }
                parsed[0]
            }
            val ceValues = responseHeaders["content-encoding"].orEmpty()
                .flatMap { it.split(',') }
                .map { it.trim().lowercase(Locale.ROOT) }
                .filter { it.isNotEmpty() }
            val isGzip = when {
                ceValues.isEmpty() -> false
                ceValues.size == 1 && ceValues[0] == "identity" -> false
                ceValues.size == 1 && ceValues[0] == "gzip" -> true
                else -> throw IOException("Unsupported HTTP Content-Encoding.")
            }
            return onResponse(statusCode, responseHeaders, isChunked, contentLength, isGzip, bufferedInput)
        }
    }

    private fun openDecodedStream(
        bufferedInput: BufferedInputStream,
        isChunked: Boolean,
        contentLength: Long?,
        isGzip: Boolean,
        limit: Int,
    ): InputStream {
        val framed: InputStream = when {
            isChunked -> ChunkedInputStream(bufferedInput)
            contentLength != null -> FixedLengthInputStream(bufferedInput, contentLength)
            else -> bufferedInput
        }
        val wireLimit = if (isGzip) limit.toLong() + GZIP_WIRE_OVERHEAD else limit.toLong() + 1L
        val capped = WireCapInputStream(framed, wireLimit)
        return if (isGzip) GZIPInputStream(capped) else capped
    }

    private fun isTokenChar(c: Char): Boolean =
        c in '0'..'9' || c in 'A'..'Z' || c in 'a'..'z' || c in "!#$%&'*+-.^_`|~"

    private fun validateMethod(method: String) {
        require(method in ALLOWED_METHODS) { "Unsupported HTTP method." }
    }

    private fun validatePath(path: String) {
        require(path.isNotEmpty() && path.length <= MAX_PATH_LENGTH && path[0] == '/' && !path.startsWith("//")) {
            "Invalid HTTP request path."
        }
        require(path.all { it.code in 0x21..0x7E && it != '#' }) {
            "Invalid HTTP request path."
        }
    }

    private fun validateHeader(name: String, value: String) {
        require(name.isNotEmpty() && name.length <= 128 && name.all { isTokenChar(it) }) {
            "Invalid HTTP header name."
        }
        require(name.lowercase(Locale.ROOT) !in FORBIDDEN_CALLER_HEADERS) {
            "Disallowed HTTP header: $name."
        }
        require(value.length <= 1024 && value.all { it == '\t' || it.code in 0x20..0x7E }) {
            "Invalid HTTP header value."
        }
    }

    private fun parseStatusCode(statusLine: String): Int {
        if (!(statusLine.startsWith("HTTP/1.1 ") || statusLine.startsWith("HTTP/1.0 ")) || statusLine.length < 12) {
            throw IOException("Invalid HTTP status line.")
        }
        if (statusLine.length > 12 && statusLine[12] != ' ') {
            throw IOException("Invalid HTTP status line.")
        }
        val codeText = statusLine.substring(9, 12)
        if (!codeText.all { it in '0'..'9' }) {
            throw IOException("Invalid HTTP status code.")
        }
        val code = codeText.toInt()
        if (code < 200 || code > 599) {
            throw IOException("Unsupported HTTP status code: $code.")
        }
        return code
    }

    private fun readHeaderLine(
        socket: Socket,
        input: InputStream,
        remainingBytes: IntArray,
        deadlineNs: Long,
        onProgress: () -> Unit,
    ): String {
        onProgress()
        val lineRemainingMs = (deadlineNs - System.nanoTime()) / 1_000_000L
        if (lineRemainingMs <= 0L) throw SocketTimeoutException("Timed out reading HTTP response headers.")
        socket.soTimeout = maxOf(1, lineRemainingMs.toInt())
        val out = ByteArrayOutputStream()
        var sawCr = false
        while (true) {
            onProgress()
            if (System.nanoTime() > deadlineNs) throw SocketTimeoutException("Timed out reading HTTP response headers.")
            val b = input.read()
            if (b < 0) throw EOFException("Unexpected end of stream in HTTP response headers.")
            remainingBytes[0]--
            if (remainingBytes[0] < 0) throw IOException("HTTP response headers exceed limit.")
            if (b == 0) throw IOException("Invalid NUL byte in HTTP response headers.")
            if (b == '\n'.code) {
                return String(out.toByteArray(), Charsets.ISO_8859_1)
            }
            if (sawCr) throw IOException("Malformed CR in HTTP response headers.")
            if (b == '\r'.code) {
                sawCr = true
            } else {
                out.write(b)
            }
        }
    }

    private class FixedLengthInputStream(
        private val source: InputStream,
        private var remaining: Long,
    ) : InputStream() {
        override fun read(): Int {
            if (remaining <= 0L) return -1
            val c = source.read()
            if (c < 0) throw EOFException("Truncated HTTP response body.")
            remaining--
            return c
        }

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (off < 0 || len < 0 || off > b.size - len) throw IndexOutOfBoundsException()
            if (len == 0) return 0
            if (remaining <= 0L) return -1
            val toRead = minOf(len.toLong(), remaining).toInt()
            val n = source.read(b, off, toRead)
            if (n < 0) throw EOFException("Truncated HTTP response body.")
            remaining -= n.toLong()
            return n
        }
    }

    private class ChunkedInputStream(
        private val source: InputStream,
        private val maxLineBytes: Int = 1024,
        private val maxTrailerBytes: Int = 8192,
    ) : InputStream() {
        private var remainingInChunk = 0L
        private var finished = false
        private var needsChunkCrlf = false

        override fun read(): Int {
            val single = ByteArray(1)
            val n = read(single, 0, 1)
            return if (n < 0) -1 else single[0].toInt() and 0xFF
        }

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (off < 0 || len < 0 || off > b.size - len) throw IndexOutOfBoundsException()
            if (len == 0) return 0
            if (finished) return -1

            while (remainingInChunk == 0L) {
                if (needsChunkCrlf) {
                    consumeCrlf()
                    needsChunkCrlf = false
                }
                val sizeLine = readCrLfLine(maxLineBytes)
                val hexPart = sizeLine.substringBefore(';').trimEnd { it == ' ' || it == '\t' }
                if (hexPart.isEmpty() || hexPart.length > 15 || !hexPart.all { it in '0'..'9' || it in 'a'..'f' || it in 'A'..'F' }) {
                    throw IOException("Invalid HTTP chunk size.")
                }
                val chunkSize = hexPart.toLong(16)
                if (chunkSize == 0L) {
                    consumeTrailers()
                    finished = true
                    return -1
                }
                remainingInChunk = chunkSize
                needsChunkCrlf = true
            }

            val toRead = minOf(len.toLong(), remainingInChunk).toInt()
            val n = source.read(b, off, toRead)
            if (n < 0) throw EOFException("Truncated chunked HTTP response.")
            remainingInChunk -= n.toLong()
            return n
        }

        private fun consumeCrlf() {
            val c1 = source.read()
            val c2 = source.read()
            if (c1 != '\r'.code || c2 != '\n'.code) {
                throw IOException("Malformed HTTP chunk terminator.")
            }
        }

        private fun consumeTrailers() {
            var consumed = 0
            while (true) {
                val remaining = maxTrailerBytes - consumed
                if (remaining < 2) throw IOException("HTTP chunked trailers exceed limit.")
                val line = readCrLfLine(remaining)
                consumed += line.length + 2
                if (line.isEmpty()) return
            }
        }

        private fun readCrLfLine(limit: Int): String {
            val out = ByteArrayOutputStream()
            var count = 0
            while (true) {
                val c = source.read()
                if (c < 0) throw EOFException("Truncated chunked HTTP response.")
                count++
                if (count > limit) throw IOException("HTTP chunk framing line exceeds limit.")
                if (c == '\r'.code) {
                    val next = source.read()
                    if (next < 0) throw EOFException("Truncated chunked HTTP response.")
                    count++
                    if (count > limit) throw IOException("HTTP chunk framing line exceeds limit.")
                    if (next != '\n'.code) throw IOException("Malformed CR in chunked HTTP response.")
                    return String(out.toByteArray(), Charsets.ISO_8859_1)
                }
                if (c == '\n'.code || c == 0) throw IOException("Malformed HTTP chunk framing.")
                out.write(c)
            }
        }
    }

    private class WireCapInputStream(
        private val source: InputStream,
        private val maxBytes: Long,
    ) : InputStream() {
        private var readSoFar = 0L

        override fun read(): Int {
            val c = source.read()
            if (c < 0) return -1
            readSoFar++
            if (readSoFar > maxBytes) throw IOException("Receiver response exceeds the selected size limit.")
            return c
        }

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (off < 0 || len < 0 || off > b.size - len) throw IndexOutOfBoundsException()
            if (len == 0) return 0
            val remainingBudget = maxBytes - readSoFar
            val toRead = minOf(len.toLong(), remainingBudget + 1L).toInt()
            val n = source.read(b, off, toRead)
            if (n < 0) return -1
            readSoFar += n.toLong()
            if (readSoFar > maxBytes) throw IOException("Receiver response exceeds the selected size limit.")
            return n
        }
    }
}
