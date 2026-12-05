package app.tallybadger.companion.core

import java.time.Duration
import java.time.Instant

/**
 * When to try to sync. Pure decisions over a clock reading, so the shell's WorkManager wiring stays thin:
 * it asks [nextAttempt] when to schedule the next run and [attemptOnWifiConnect] when Wi-Fi comes up.
 * Android may defer background work, so the times are approximate.
 */
object SyncSchedule {
    val RETRY_INTERVAL: Duration = Duration.ofHours(1)
    val CACHE_INTERVAL: Duration = Duration.ofHours(24)
    val HISTORY_RETENTION: Duration = Duration.ofDays(90)

    fun cacheDue(cache: ReferenceCache?, now: Instant): Boolean =
        cache == null || !now.isBefore(cache.refreshedAt.plus(CACHE_INTERVAL))

    /**
     * Uploaded Captures still in review need their status looked up (the desktop may have posted or discarded them),
     * at most hourly since the last attempt.
     */
    fun statusRefreshDue(awaitingStatusCount: Int, lastAttemptAt: Instant?, now: Instant): Boolean =
        awaitingStatusCount > 0 && (lastAttemptAt == null || !now.isBefore(lastAttemptAt.plus(RETRY_INTERVAL)))

    fun attemptOnWifiConnect(
        waitingCount: Int, cache: ReferenceCache?, now: Instant,
        awaitingStatusCount: Int = 0, lastAttemptAt: Instant? = null,
    ): Boolean = waitingCount > 0 || cacheDue(cache, now) || statusRefreshDue(awaitingStatusCount, lastAttemptAt, now)

    /**
     * When the next background attempt should run: hourly while Captures wait or uploaded ones are still in review, otherwise when the daily cache
     * refresh falls due. Null means do not retry on a timer: the owner has to pair again first.
     */
    fun nextAttempt(
        now: Instant, state: SyncState, waitingCount: Int, cache: ReferenceCache?, awaitingStatusCount: Int = 0,
    ): Instant? {
        if (state.lastFailure == ApiError.KeyRevoked || state.lastFailure == ApiError.CertificateChanged) return null
        val due = if (waitingCount > 0 || awaitingStatusCount > 0) {
            state.lastAttemptAt?.plus(RETRY_INTERVAL) ?: now
        } else {
            cache?.refreshedAt?.plus(CACHE_INTERVAL) ?: now
        }
        return if (due.isBefore(now)) now else due
    }
}
