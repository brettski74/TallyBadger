package app.tallybadger.companion.core

import okhttp3.OkHttpClient
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

/** The server presented a public key other than the one the phone paired with. */
class PinMismatchException(val presented: String) :
    CertificateException("Server public key hash $presented is not the pinned public key hash")

/**
 * Trusts exactly one public key: the leaf whose SubjectPublicKeyInfo SHA-256 was paired, so a renewal that
 * keeps the key is accepted and a new key is not. Neither the system CA store
 * nor the rest of the chain matters, so a CA-signed certificate is no more trusted than a self-signed one.
 */
class PinnedTrustManager(pinnedSha256: String) : X509TrustManager {
    private val pinned = pinnedSha256.lowercase()

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        val leaf = chain?.firstOrNull() ?: throw CertificateException("Server presented no certificate")
        val presented = publicKeyHash(leaf)
        if (presented != pinned) throw PinMismatchException(presented)
    }

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) =
        throw CertificateException("Client certificates are not used")

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()

    companion object {
        fun publicKeyHash(cert: X509Certificate): String =
            MessageDigest.getInstance("SHA-256").digest(cert.publicKey.encoded).joinToString("") { "%02x".format(it) }
    }
}

object PinnedHttp {
    /**
     * An HTTP client that only talks to a server presenting the pinned public key. Host names are not
     * checked: a self-signed certificate is identified by its key hash, not by the name it was issued for.
     */
    fun client(pinnedSha256: String): OkHttpClient {
        val trust = PinnedTrustManager(pinnedSha256)
        val context = SSLContext.getInstance("TLS").apply { init(null, arrayOf(trust), null) }
        return OkHttpClient.Builder()
            .sslSocketFactory(context.socketFactory, trust)
            .hostnameVerifier(HostnameVerifier { _, _ -> true })
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            .build()
    }
}
