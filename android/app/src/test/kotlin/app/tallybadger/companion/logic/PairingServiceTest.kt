package app.tallybadger.companion.logic

import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.ApiResult
import app.tallybadger.companion.core.InstanceInfo
import app.tallybadger.companion.core.InstanceKind
import app.tallybadger.companion.core.Pairing
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PairingServiceTest {
    private class MemoryStorage : PairingStorage {
        var saved: Paired? = null
        var cleared = 0
        override fun load() = saved
        override fun save(paired: Paired) { saved = paired }
        override fun clear() { saved = null; cleared++ }
    }

    private val sha = "cd".repeat(32)
    private val qr = """{"v":${Pairing.SUPPORTED_VERSION},"url":"https://home.lan:8443","key":"tbk_secret","sha256":"$sha"}"""
    private val info = InstanceInfo("Home", InstanceKind.UAT, "20261201-0900")

    private fun service(storage: PairingStorage, result: ApiResult<InstanceInfo>, unpaired: () -> Unit = {}) =
        PairingService(storage, health = { result }, onUnpaired = unpaired)

    @Test
    fun `scanning a pairing code stores it with the Instance's name and kind`() {
        val storage = MemoryStorage()
        val outcome = service(storage, ApiResult.Success(info)).pair(qr)
        assertEquals(PairOutcome.Paired(info), outcome)
        assertEquals("https://home.lan:8443", storage.saved?.pairing?.url)
        assertEquals(info, storage.saved?.info)
    }

    @Test
    fun `a changed certificate is reported and nothing is stored`() {
        val storage = MemoryStorage()
        val outcome = assertIs<PairOutcome.Failed>(service(storage, ApiResult.Failure(ApiError.CertificateChanged)).pair(qr))
        assertTrue(outcome.message.contains("certificate", ignoreCase = true))
        assertNull(storage.saved)
    }

    @Test
    fun `an unreachable Instance is reported and nothing is stored`() {
        val storage = MemoryStorage()
        val outcome = assertIs<PairOutcome.Failed>(
            service(storage, ApiResult.Failure(ApiError.Unreachable("timeout"))).pair(qr),
        )
        assertTrue(outcome.message.contains("home network", ignoreCase = true))
        assertNull(storage.saved)
    }

    @Test
    fun `a download code or garbage is not accepted as pairing`() {
        val storage = MemoryStorage()
        val s = service(storage, ApiResult.Success(info))
        assertTrue(assertIs<PairOutcome.Failed>(s.pair("https://home.lan:8443/companion-app/apk")).message.contains("download"))
        assertIs<PairOutcome.Failed>(s.pair("hello"))
        assertNull(storage.saved)
    }

    @Test
    fun `unpairing deletes the secret and tells the app to forget cached data`() {
        val storage = MemoryStorage()
        var forgotten = false
        val s = service(storage, ApiResult.Success(info)) { forgotten = true }
        s.pair(qr)
        s.unpair()
        assertNull(storage.saved)
        assertEquals(1, storage.cleared)
        assertTrue(forgotten)
        assertFalse(storage.load() != null)
    }

    @Test
    fun `a pairing never prints its key`() {
        assertFalse(Pairing.parse(qr).toString().contains("tbk_secret"))
    }
}
