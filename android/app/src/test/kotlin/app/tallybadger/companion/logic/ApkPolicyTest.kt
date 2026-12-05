package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Pairing
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ApkPolicyTest {
    private val pairing = Pairing(2, "https://home.lan:8443", "secret", "a".repeat(64))

    @Test
    fun `paired downloads come only from the paired Instance and are pinned`() {
        val own = "https://home.lan:8443/companion-app/apk"
        assertEquals(DownloadPlan.Pinned(own), ApkPolicy.plan(own, pairing, confirmed = false))
        val other = ApkPolicy.plan("https://evil.example/companion-app/apk", pairing, confirmed = true)
        assertIs<DownloadPlan.Rejected>(other)
        assertTrue("evil.example" in other.message)
        assertIs<DownloadPlan.Rejected>(ApkPolicy.plan("https://home.lan:9999/companion-app/apk", pairing, true))
    }

    @Test
    fun `unpaired downloads show the host and need confirmation`() {
        val url = "https://tally.example/companion-app/apk"
        assertEquals(DownloadPlan.NeedsConfirmation(url, "tally.example"), ApkPolicy.plan(url, null, confirmed = false))
        assertEquals(DownloadPlan.Unpinned(url), ApkPolicy.plan(url, null, confirmed = true))
        assertIs<DownloadPlan.Rejected>(ApkPolicy.plan("not a url", null, confirmed = true))
    }

    private val installed = ApkInfo("app.tallybadger.companion", 100, setOf("aa"))

    @Test
    fun `a newer build of this app signed by the same key passes`() {
        assertNull(ApkCheck.problem(ApkInfo("app.tallybadger.companion", 101, setOf("aa")), installed))
    }

    @Test
    fun `other packages, old versions and other signers are refused`() {
        assertTrue(ApkCheck.problem(null, installed)!!.contains("not a valid"))
        assertTrue(ApkCheck.problem(ApkInfo("evil.app", 200, setOf("aa")), installed)!!.contains("different app"))
        assertTrue(ApkCheck.problem(ApkInfo("app.tallybadger.companion", 100, setOf("aa")), installed)!!.contains("not newer"))
        assertTrue(ApkCheck.problem(ApkInfo("app.tallybadger.companion", 99, setOf("aa")), installed)!!.contains("not newer"))
        assertTrue(ApkCheck.problem(ApkInfo("app.tallybadger.companion", 101, setOf("bb")), installed)!!.contains("same key"))
        assertTrue(ApkCheck.problem(ApkInfo("app.tallybadger.companion", 101, emptySet()), installed)!!.contains("same key"))
    }
}
