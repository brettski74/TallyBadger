package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Pairing
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs

class QrContentTest {
    private val sha = "ab".repeat(32)
    private val pairingJson = """{"v":${Pairing.SUPPORTED_VERSION},"url":"https://home.lan:8443","key":"tbk_secret","sha256":"$sha"}"""

    @Test
    fun `a pairing payload is recognised`() {
        val c = assertIs<QrContent.PairingCode>(QrContent.classify(pairingJson))
        assertEquals("https://home.lan:8443", c.pairing.url)
    }

    @Test
    fun `a download link is recognised`() {
        val c = assertIs<QrContent.DownloadLink>(QrContent.classify(" https://home.lan:8443/companion-app/apk "))
        assertEquals("https://home.lan:8443/companion-app/apk", c.url)
    }

    @Test
    fun `a plain http or unrelated link is not a download link`() {
        assertIs<QrContent.Unknown>(QrContent.classify("http://home.lan/companion-app/apk"))
        assertIs<QrContent.Unknown>(QrContent.classify("https://example.com/"))
        assertIs<QrContent.Unknown>(QrContent.classify("hello"))
    }

    @Test
    fun `a broken pairing payload explains itself and never echoes the key`() {
        val c = assertIs<QrContent.Unknown>(
            QrContent.classify("""{"v":${Pairing.SUPPORTED_VERSION + 1},"url":"https://h","key":"tbk_secret","sha256":"$sha"}"""),
        )
        assertEquals(false, c.reason.contains("tbk_secret"))
    }
}
