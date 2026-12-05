package app.tallybadger.capture.sync

import android.content.Context
import app.tallybadger.capture.core.ApiResult
import app.tallybadger.capture.core.InstanceClient
import app.tallybadger.capture.core.PinnedHttp
import app.tallybadger.capture.core.SyncEngine
import app.tallybadger.capture.core.SyncOutcome
import app.tallybadger.capture.core.SyncReport
import app.tallybadger.capture.data.PdfRenderCompressor
import app.tallybadger.capture.data.RoomCaptureStore
import app.tallybadger.capture.logic.AppUpdate
import app.tallybadger.capture.logic.PairingStorage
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
        SyncNotifier.show(context, report)
        report
    }

    /** The Instance's `/capture-app/version` body when it offers an app, null otherwise (404 in dev). */
    private fun fetchOfferedVersion(pairing: app.tallybadger.capture.core.Pairing): String? = try {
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
