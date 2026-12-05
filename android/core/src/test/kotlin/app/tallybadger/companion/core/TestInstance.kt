package app.tallybadger.companion.core

import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import java.security.MessageDigest

/** A MockWebServer speaking HTTPS with a real self-signed certificate. */
class TestInstance(val certificate: HeldCertificate = selfSigned()) : AutoCloseable {
    val server = MockWebServer()

    init {
        val serverCerts = HandshakeCertificates.Builder().heldCertificate(certificate).build()
        server.useHttps(serverCerts.sslSocketFactory(), false)
        server.start()
    }

    val publicKeyHash: String get() = publicKeyHashOf(certificate)

    fun pairing(key: String = "tbk_test.secret", pinned: String = publicKeyHash) =
        Pairing(version = 2, url = server.url("/").toString().trimEnd('/'), key = key, sha256 = pinned)

    override fun close() = server.shutdown()

    companion object {
        fun selfSigned(): HeldCertificate = HeldCertificate.Builder()
            .commonName("tallybadger.lan")
            .addSubjectAlternativeName("localhost")
            .build()

        fun publicKeyHashOf(cert: HeldCertificate): String =
            MessageDigest.getInstance("SHA-256").digest(cert.keyPair.public.encoded)
                .joinToString("") { "%02x".format(it) }
    }
}
