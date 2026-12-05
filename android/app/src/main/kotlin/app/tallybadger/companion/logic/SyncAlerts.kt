package app.tallybadger.companion.logic

import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.SyncOutcome
import app.tallybadger.companion.core.SyncReport
import java.time.Duration
import java.time.Instant

/** Something that stops Captures reaching the Instance until the owner acts. [key] identifies the kind of problem. */
data class SyncProblem(val key: String, val text: String)

/** What to do with the "sync stopped" notification after a run. */
sealed interface ProblemAlert {
    data class Show(val problem: SyncProblem) : ProblemAlert

    /** Sync works again: take the notification down. */
    data object Clear : ProblemAlert

    /** Nothing new: the owner was already told about this problem, or there is none. */
    data object Keep : ProblemAlert
}

/**
 * Decides the notifications that say sync has stopped working. Pairing and key problems are reported at once;
 * an Instance that only fails to answer (offline, away, server errors) is reported once Captures have waited
 * [STALLED_AFTER] since it last answered, because a phone away from home fails like that routinely.
 * Each problem is announced once, not on every hourly attempt, until sync reaches the Instance again.
 */
object SyncAlerts {
    val STALLED_AFTER: Duration = Duration.ofDays(2)

    fun problem(report: SyncReport, waiting: Int, lastReachedAt: Instant?, now: Instant): SyncProblem? {
        val error = (report.outcome as? SyncOutcome.Failed)?.error ?: return null
        return when (error) {
            ApiError.CertificateChanged -> SyncProblem("certificate", "Sync stopped: ${FailureText.of(error)}")
            ApiError.KeyRevoked -> SyncProblem("key-revoked", "Sync stopped: ${FailureText.of(error)}")
            ApiError.Forbidden -> SyncProblem("forbidden", "Sync stopped: ${FailureText.of(error)}")
            is ApiError.Unreachable, is ApiError.Rejected, is ApiError.ServerError -> {
                if (waiting <= 0 || lastReachedAt == null) return null
                if (Duration.between(lastReachedAt, now) < STALLED_AFTER) return null
                val count = "$waiting ${if (waiting == 1) "Capture is" else "Captures are"} waiting"
                SyncProblem(
                    "stalled",
                    "$count: the Instance hasn't answered for ${Duration.between(lastReachedAt, now).toDays()} days. " +
                        FailureText.of(error),
                )
            }
        }
    }

    fun alert(report: SyncReport, problem: SyncProblem?, lastShownKey: String?): ProblemAlert = when {
        problem != null && problem.key != lastShownKey -> ProblemAlert.Show(problem)
        problem != null -> ProblemAlert.Keep
        report.outcome is SyncOutcome.Reached && lastShownKey != null -> ProblemAlert.Clear
        else -> ProblemAlert.Keep
    }

    /** The notification for Captures this run set aside for the owner (retake, or details the Instance refused). */
    fun needsOwner(report: SyncReport): String? {
        if (report.blocked <= 0) return null
        val n = report.blocked
        return "$n ${if (n == 1) "Capture needs" else "Captures need"} you: open the app to retake or fix the details."
    }
}
