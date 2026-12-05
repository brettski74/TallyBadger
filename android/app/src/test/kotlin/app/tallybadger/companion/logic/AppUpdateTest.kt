package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Pairing
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class AppUpdateTest {
    @Test
    fun `the version endpoint reply is parsed`() {
        val v = AppUpdate.parseVersion("""{"version_name":"20261201-0900","version_code":3000123}""")
        assertEquals(AppVersion("20261201-0900", 3000123), v)
    }

    @Test
    fun `a reply that is not a version is ignored`() {
        assertNull(AppUpdate.parseVersion("""{"detail":"Not Found"}"""))
        assertNull(AppUpdate.parseVersion("not json"))
    }

    @Test
    fun `only a higher version code is an update`() {
        val installed = AppVersion("a", 100)
        assertTrue(AppUpdate.isNewer(AppVersion("b", 101), installed))
        assertFalse(AppUpdate.isNewer(AppVersion("b", 100), installed))
        assertFalse(AppUpdate.isNewer(AppVersion("b", 99), installed))
    }

    private val pairing = Pairing(1, "https://home.lan:8443", "secret", "a".repeat(64))

    @Test
    fun `the paired Instance is recognised by scheme host and port`() {
        assertTrue(AppUpdate.isPairedInstance("https://home.lan:8443/companion-app/apk", pairing))
        assertTrue(AppUpdate.isPairedInstance("https://HOME.lan:8443/x", pairing))
        assertFalse(AppUpdate.isPairedInstance("https://home.lan/companion-app/apk", pairing))
        assertFalse(AppUpdate.isPairedInstance("https://evil.example:8443/companion-app/apk", pairing))
        assertFalse(AppUpdate.isPairedInstance("https://home.lan:8443.evil.example/x", pairing))
        assertFalse(AppUpdate.isPairedInstance("not a url", pairing))
        assertFalse(AppUpdate.isPairedInstance("https://home.lan:8443/x", null))
    }

    @Test
    fun `the paired Instance serves its own app`() {
        assertEquals("https://home.lan:8443/companion-app/apk", AppUpdate.apkUrl(pairing))
        assertEquals("https://home.lan:8443/companion-app/version", AppUpdate.versionUrl(pairing))
    }
}
