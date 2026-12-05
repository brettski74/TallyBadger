package app.tallybadger.companion.core

import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import java.io.File
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertTrue

class ApkDownloaderTest {
    private val instance = TestInstance()
    private val dir = kotlin.io.path.createTempDirectory("apk").toFile()
    private val target = File(dir, "updates/app.apk")
    private val url get() = instance.server.url("/companion-app/apk").toString()

    @AfterTest fun tearDown() {
        instance.close()
        dir.deleteRecursively()
    }

    @Test
    fun `a pinned download saves the file`() {
        instance.server.enqueue(MockResponse().setBody("PK-apk-bytes"))
        val result = ApkDownloader.fetch(PinnedHttp.client(instance.publicKeyHash), url, target)
        assertEquals(ApkFetch.Saved(target), result)
        assertEquals("PK-apk-bytes", target.readText())
    }

    @Test
    fun `a pin mismatch is a changed certificate, not an untrusted one`() {
        instance.server.enqueue(MockResponse().setBody("PK"))
        val other = TestInstance.publicKeyHashOf(TestInstance.selfSigned())
        val result = ApkDownloader.fetch(PinnedHttp.client(other), url, target)
        assertEquals(ApkFetch.CertificateChanged, result)
        assertFalse(target.exists())
        assertEquals(0, instance.server.requestCount)
    }

    @Test
    fun `an unpaired client that distrusts the certificate reports it as untrusted`() {
        instance.server.enqueue(MockResponse().setBody("PK"))
        assertIs<ApkFetch.Untrusted>(ApkDownloader.fetch(OkHttpClient(), url, target))
    }

    @Test
    fun `an HTTP error is reported with its code`() {
        instance.server.enqueue(MockResponse().setResponseCode(404))
        assertEquals(ApkFetch.HttpError(404), ApkDownloader.fetch(PinnedHttp.client(instance.publicKeyHash), url, target))
    }

    @Test
    fun `redirects are not followed`() {
        instance.server.enqueue(MockResponse().setResponseCode(302).setHeader("Location", "https://elsewhere.example/a.apk"))
        val result = ApkDownloader.fetch(PinnedHttp.client(instance.publicKeyHash), url, target)
        assertTrue(result is ApkFetch.HttpError && result.code == 302)
    }
}
