package io.maggar.engine

import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket

/**
 * Para probar la interfaz en un navegador sin móvil: sirve linux/maggar/web y responde a /api
 * con el mismo Host que usa la app. Solo se ejecuta con MAGGAR_DEV_SERVER=<puerto>.
 */
class DevServer {
    @Test fun serve() {
        val port = System.getenv("MAGGAR_DEV_SERVER")?.toIntOrNull()
        assumeTrue(port != null)
        val web = File("../../linux/maggar/web").canonicalFile
        val dir = createTempDir("maggar-dev")
        val host = Host(object : Host.Storage {
            override fun read(name: String) = File(dir, name).takeIf { it.exists() }?.readText()
            override fun write(name: String, text: String) = File(dir, name).writeText(text)
            override fun rename(from: String, to: String) { File(dir, from).renameTo(File(dir, to)) }
        }, "0.1.0-dev")
        Thread({ while (true) { host.tick(); Thread.sleep(33) } }, "tick").apply { isDaemon = true; start() }
        val server = ServerSocket(port!!, 50, InetAddress.getByName("127.0.0.1"))
        Thread({
            while (true) {
                val sock = server.accept()
                Thread {
                    sock.use { sk ->
                        val inp = sk.getInputStream().buffered()
                        fun line(): String { val b = StringBuilder(); while (true) { val c = inp.read(); if (c < 0 || c == '\n'.code) break; if (c != '\r'.code) b.append(c.toChar()) }; return b.toString() }
                        val first = line().split(" ")
                        var len = 0
                        while (true) { val h = line(); if (h.isEmpty()) break; if (h.lowercase().startsWith("content-length:")) len = h.substring(15).trim().toInt() }
                        val reqBody = ByteArray(len); var got = 0
                        while (got < len) { val n = inp.read(reqBody, got, len - got); if (n < 0) break; got += n }
                        val path = first.getOrElse(1) { "/" }.substringBefore('?')
                        val (code, type, body) = if (path == "/api") {
                            Triple(200, "application/json", Json.stringify(host.ui(Json.parse(reqBody.toString(Charsets.UTF_8)).asMap() ?: emptyMap())).toByteArray())
                        } else {
                            val f = File(web, if (path == "/") "index.html" else path.trimStart('/')).canonicalFile
                            if (f.path.startsWith(web.path) && f.isFile) Triple(200, when (f.extension) {
                                "html" -> "text/html; charset=utf-8"; "js" -> "text/javascript"; "css" -> "text/css"; "svg" -> "image/svg+xml"; else -> "application/octet-stream"
                            }, f.readBytes()) else Triple(404, "text/plain", "no".toByteArray())
                        }
                        val out = sk.getOutputStream()
                        out.write("HTTP/1.1 $code X\r\nContent-Type: $type\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n".toByteArray())
                        out.write(body); out.flush()
                    }
                }.start()
            }
        }, "http").apply { isDaemon = true; start() }
        Thread.sleep((System.getenv("MAGGAR_DEV_SECONDS")?.toLongOrNull() ?: 120) * 1000)
        server.close()
    }
}
