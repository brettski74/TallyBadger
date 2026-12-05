package app.tallybadger.companion.sync

import android.content.Context
import app.tallybadger.companion.core.ApiResult
import app.tallybadger.companion.core.InstanceClient
import app.tallybadger.companion.core.PinnedHttp
import app.tallybadger.companion.core.SyncEngine
import app.tallybadger.companion.core.SyncOutcome
import app.tallybadger.companion.core.SyncReport
import app.tallybadger.companion.data.PdfRenderCompressor
import app.tallybadger.companion.data.RoomCaptureStore
import app.tallybadger.companion.logic.AppUpdate
import app.tallybadger.companion.logic.PairingStorage
import okhttp3.Request
import java.time.Clock

/** One sync attempt end to end: the core engine, then the version check and the notification. */
class SyncRunner(
    private val context: Context,
    private val store: RoomCaptureStore,
    private val pairings: PairingStorage,
) {
    private val lock = Any()

    /** Blocking. Returns null when the phone is not paired. Only one run at a time. */
    fun run(manual: Boolean): SyncReport? = synchronized(lock) {
        val paired = pairings.load() ?: return null
        val client = InstanceClient(paired.pairing)
        val engine = SyncEngine(client, store, Clock.systemUTC(), PdfRenderCompressor(context.cacheDir))
        val report = engine.sync(manual)
        if (report.outcome is SyncOutcome.Reached) {
            (client.health() as? ApiResult.Success)?.let { pairings.save(paired.copy(info = it.value)) }
            store.saveOfferedVersion(fetchOfferedVersion(paired.pairing))
        }
        SyncNotifier.show(context, report, store.waitingCount(), store.loadSyncState().lastReachedAt)
        report
    }

    /** The Instance's `/companion-app/version` body when it offers an app, null otherwise (404 in dev). */
    private fun fetchOfferedVersion(pairing: app.tallybadger.companion.core.Pairing): String? = try {
        val http = PinnedHttp.client(pairing.sha256)
        val request = Request.Builder().url(AppUpdate.versionUrl(pairing)).get().build()
        http.newCall(request).execute().use { response ->
            val body = response.body?.string().orEmpty()
            if (response.isSuccessful && AppUpdate.parseVersion(body) != null) body else null
        }
    } catch (_: Exception) {
        null
    }
}
