package app.tallybadger.capture

import android.app.Application
import android.content.Context
import app.tallybadger.capture.core.InstanceClient
import app.tallybadger.capture.data.CaptureDatabase
import app.tallybadger.capture.data.KeystorePairingStorage
import app.tallybadger.capture.data.RoomCaptureStore
import app.tallybadger.capture.logic.PairingService
import app.tallybadger.capture.sync.AppInstaller
import app.tallybadger.capture.sync.SyncRunner
import app.tallybadger.capture.sync.SyncScheduler
import java.io.File

/** Wires the pieces together once per process. */
class AppContainer(context: Context) {
    val store = RoomCaptureStore(CaptureDatabase.open(context).dao(), File(context.filesDir, "captures"))
    val pairings = KeystorePairingStorage(context)
    val installer = AppInstaller(context)
    val syncRunner = SyncRunner(context, store, pairings)
    val pairingService = PairingService(
        storage = pairings,
        health = { InstanceClient(it).health() },
        onUnpaired = {
            store.clearReferenceData()
            SyncScheduler.cancel(context)
        },
    )
}

class CaptureApp : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
    }
}
