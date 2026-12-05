package app.tallybadger.companion.core

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class PairingTest {
    private val sha = "ab".repeat(32)

    @Test
    fun `the API key never appears in toString`() {
        val pairing = Pairing.parse("""{"v":2,"url":"https://tb.lan:9443","key":"tbk_super_secret_value","sha256":"$sha"}""")
        val text = pairing.toString()
        assertFalse(text.contains("tbk_super_secret_value"), text)
        assertTrue(text.contains("tb.lan"), text)
    }
}
