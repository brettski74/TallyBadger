package app.tallybadger.companion.logic

import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.SyncOutcome
import app.tallybadger.companion.core.SyncReport
import java.time.Duration
import java.time.Instant
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class SyncAlertsTest {
    private val now = Instant.parse("2026-12-05T10:00:00Z")
    private fun failed(error: ApiError) = SyncReport(SyncOutcome.Failed(error))
    private val reached = SyncReport(SyncOutcome.Reached)

    @Test
    fun `pairing and key problems are reported at once`() {
        val recently = now.minusSeconds(60)
        val cert = SyncAlerts.problem(failed(ApiError.CertificateChanged), 0, recently, now)
        assertEquals("certificate", cert?.key)
        assertTrue(cert!!.text.contains("pair again", ignoreCase = true))
        assertEquals("key-revoked", SyncAlerts.problem(failed(ApiError.KeyRevoked), 0, recently, now)?.key)
        assertEquals("forbidden", SyncAlerts.problem(failed(ApiError.Forbidden), 0, null, now)?.key)
    }

    @Test
    fun `an unreachable Instance is a problem only once Captures have waited past the threshold`() {
        val error = failed(ApiError.Unreachable("timeout"))
        val longAgo = now.minus(SyncAlerts.STALLED_AFTER).minusSeconds(60)
        assertNull(SyncAlerts.problem(error, 2, now.minus(Duration.ofHours(30)), now))
        assertNull(SyncAlerts.problem(error, 0, longAgo, now))
        assertNull(SyncAlerts.problem(error, 2, null, now))
        val stalled = SyncAlerts.problem(error, 2, longAgo, now)
        assertEquals("stalled", stalled?.key)
        assertTrue(stalled!!.text.startsWith("2 Captures are waiting: the Instance hasn't answered for 2 days."))
        assertEquals("stalled", SyncAlerts.problem(failed(ApiError.ServerError(502)), 1, longAgo, now)?.key)
    }

    @Test
    fun `no problem when the run reached the Instance or had nothing to do`() {
        assertNull(SyncAlerts.problem(reached, 3, now.minus(Duration.ofDays(9)), now))
        assertNull(SyncAlerts.problem(SyncReport(SyncOutcome.Idle), 3, now.minus(Duration.ofDays(9)), now))
    }

    @Test
    fun `each problem is announced once, and cleared when sync works again`() {
        val problem = SyncProblem("certificate", "Sync stopped")
        val report = failed(ApiError.CertificateChanged)
        assertEquals(ProblemAlert.Show(problem), SyncAlerts.alert(report, problem, null))
        assertEquals(ProblemAlert.Keep, SyncAlerts.alert(report, problem, "certificate"))
        assertEquals(ProblemAlert.Show(problem), SyncAlerts.alert(report, problem, "stalled"))
        assertEquals(ProblemAlert.Clear, SyncAlerts.alert(reached, null, "certificate"))
        assertEquals(ProblemAlert.Keep, SyncAlerts.alert(reached, null, null))
        assertEquals(ProblemAlert.Keep, SyncAlerts.alert(failed(ApiError.Unreachable("x")), null, "certificate"))
    }

    @Test
    fun `Captures set aside for the owner are announced`() {
        assertNull(SyncAlerts.needsOwner(reached))
        assertEquals(
            "1 Capture needs you: open the app to retake or fix the details.",
            SyncAlerts.needsOwner(SyncReport(SyncOutcome.Reached, blocked = 1)),
        )
        assertNotNull(SyncAlerts.needsOwner(SyncReport(SyncOutcome.Failed(ApiError.KeyRevoked), blocked = 2)))
    }
}
