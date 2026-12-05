package app.tallybadger.companion.sync

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import app.tallybadger.companion.CompanionApp
import app.tallybadger.companion.core.SyncSchedule
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.time.Instant
import java.util.concurrent.TimeUnit

/** A background sync attempt. The decisions about whether to try come from the core [SyncSchedule]. */
class SyncWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val container = (applicationContext as CompanionApp).container
        val store = container.store
        val now = Instant.now()
        val state = store.loadSyncState()
        val waiting = store.waitingCount()
        val cache = store.loadCache()
        val inReview = store.uploadedAwaitingFinalStatus().size
        val mayTry = SyncSchedule.nextAttempt(now, state, waiting, cache, inReview) != null &&
            SyncSchedule.attemptOnWifiConnect(waiting, cache, now, inReview, state.lastAttemptAt)
        if (mayTry) container.syncRunner.run(manual = false)
        Result.success()
    }
}

object SyncScheduler {
    private const val PERIODIC = "sync-hourly"
    private const val SOON = "sync-soon"

    // Home Instances are on the LAN, so background syncs wait for an unmetered (Wi-Fi) network.
    private val wifi = Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).build()

    /** About hourly while paired. The worker itself decides whether anything is due. */
    fun ensurePeriodic(context: Context) {
        val request = PeriodicWorkRequestBuilder<SyncWorker>(SyncSchedule.RETRY_INTERVAL.toMinutes(), TimeUnit.MINUTES)
            .setConstraints(wifi).build()
        WorkManager.getInstance(context)
            .enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, request)
    }

    /** Try as soon as Wi-Fi is available: after saving a Capture, and each time the app starts. */
    fun syncSoon(context: Context) {
        val request = OneTimeWorkRequestBuilder<SyncWorker>().setConstraints(wifi).build()
        WorkManager.getInstance(context).enqueueUniqueWork(SOON, ExistingWorkPolicy.REPLACE, request)
    }

    fun cancel(context: Context) {
        WorkManager.getInstance(context).cancelUniqueWork(PERIODIC)
        WorkManager.getInstance(context).cancelUniqueWork(SOON)
    }
}
