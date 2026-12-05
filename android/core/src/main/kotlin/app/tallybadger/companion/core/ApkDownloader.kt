package app.tallybadger.companion.core

import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.IOException
import javax.net.ssl.SSLException

sealed interface ApkFetch {
    data class Saved(val file: File) : ApkFetch

    data class HttpError(val code: Int) : ApkFetch

    /** The server presented a public key other than the paired one. Never a reason to fall back to a browser. */
    data object CertificateChanged : ApkFetch

    /** The TLS handshake failed for another reason (for example, an unpaired download from a self-signed server). */
    data class Untrusted(val reason: String) : ApkFetch

    data class Failed(val reason: String) : ApkFetch
}

/** Fetches an APK file with the given client. Redirects are not followed, so a pinned client stays on its host. */
object ApkDownloader {
    fun fetch(client: OkHttpClient, url: String, target: File): ApkFetch {
        val http = client.newBuilder().followRedirects(false).followSslRedirects(false).build()
        return try {
            http.newCall(Request.Builder().url(url).get().build()).execute().use { response ->
                if (!response.isSuccessful) return ApkFetch.HttpError(response.code)
                target.parentFile?.mkdirs()
                response.body!!.byteStream().use { input -> target.outputStream().use { input.copyTo(it) } }
                ApkFetch.Saved(target)
            }
        } catch (e: IOException) {
            target.delete()
            val causes = generateSequence<Throwable>(e) { it.cause?.takeIf { c -> c !== it } }.toList()
            when {
                causes.any { it is PinMismatchException } -> ApkFetch.CertificateChanged
                e is SSLException -> ApkFetch.Untrusted(e.message ?: e.javaClass.simpleName)
                else -> ApkFetch.Failed(e.message ?: e.javaClass.simpleName)
            }
        }
    }
}
