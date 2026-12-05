package app.tallybadger.companion.core

import java.time.Duration
import java.time.Instant
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class SyncScheduleTest {
    private val now = Instant.parse("2026-12-05T12:00:00Z")
    private fun cache(age: Duration) = ReferenceCache(emptyList(), emptyList(), 1, refreshedAt = now.minus(age))

    @Test
    fun `cache refresh is due when absent or a day old`() {
        assertTrue(SyncSchedule.cacheDue(null, now))
        assertFalse(SyncSchedule.cacheDue(cache(Duration.ofHours(23)), now))
        assertTrue(SyncSchedule.cacheDue(cache(Duration.ofHours(24)), now))
    }

    @Test
    fun `joining Wi-Fi triggers an attempt when captures wait or the cache is due`() {
        assertTrue(SyncSchedule.attemptOnWifiConnect(waitingCount = 2, cache = cache(Duration.ofMinutes(5)), now = now))
        assertTrue(SyncSchedule.attemptOnWifiConnect(waitingCount = 0, cache = cache(Duration.ofDays(2)), now = now))
        assertFalse(SyncSchedule.attemptOnWifiConnect(waitingCount = 0, cache = cache(Duration.ofHours(2)), now = now))
    }

    @Test
    fun `while captures wait the next attempt is an hour after the last one`() {
        val state = SyncState(lastAttemptAt = now.minus(Duration.ofMinutes(20)))
        assertEquals(now.plus(Duration.ofMinutes(40)), SyncSchedule.nextAttempt(now, state, 3, cache(Duration.ofHours(1))))
    }

    @Test
    fun `an overdue hourly attempt is due now and a first attempt is immediate`() {
        val stale = SyncState(lastAttemptAt = now.minus(Duration.ofHours(5)))
        assertEquals(now, SyncSchedule.nextAttempt(now, stale, 1, cache(Duration.ZERO)))
        assertEquals(now, SyncSchedule.nextAttempt(now, SyncState(), 1, cache(Duration.ZERO)))
    }

    @Test
    fun `with nothing waiting the next attempt is the daily cache refresh`() {
        assertEquals(now.plus(Duration.ofHours(18)), SyncSchedule.nextAttempt(now, SyncState(), 0, cache(Duration.ofHours(6))))
        assertEquals(now, SyncSchedule.nextAttempt(now, SyncState(), 0, null))
    }

    @Test
    fun `retrying stops until the owner acts after a revoked key or a changed certificate`() {
        for (failure in listOf(ApiError.KeyRevoked, ApiError.CertificateChanged)) {
            assertNull(SyncSchedule.nextAttempt(now, SyncState(lastFailure = failure), 2, cache(Duration.ofDays(3))))
        }
        // An unreachable Instance is just "not home yet": keep trying hourly.
        val offline = SyncState(lastAttemptAt = now, lastFailure = ApiError.Unreachable("offline"))
        assertEquals(now.plus(Duration.ofHours(1)), SyncSchedule.nextAttempt(now, offline, 2, null))
    }

    @Test
    fun `uploaded captures still in review keep the hourly refresh going`() {
        val state = SyncState(lastAttemptAt = now.minus(Duration.ofMinutes(20)))
        val fresh = cache(Duration.ofHours(1))
        assertEquals(now.plus(Duration.ofMinutes(40)), SyncSchedule.nextAttempt(now, state, 0, fresh, awaitingStatusCount = 2))
        assertFalse(SyncSchedule.attemptOnWifiConnect(0, fresh, now, awaitingStatusCount = 2, lastAttemptAt = state.lastAttemptAt))
        assertTrue(SyncSchedule.attemptOnWifiConnect(0, fresh, now, awaitingStatusCount = 2, lastAttemptAt = now.minus(Duration.ofHours(1))))
        assertTrue(SyncSchedule.attemptOnWifiConnect(0, fresh, now, awaitingStatusCount = 1, lastAttemptAt = null))
        assertFalse(SyncSchedule.attemptOnWifiConnect(0, fresh, now, awaitingStatusCount = 0, lastAttemptAt = null))
    }
}
