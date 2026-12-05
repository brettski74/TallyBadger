package app.tallybadger.companion

import android.app.Application
import android.content.Context
import app.tallybadger.companion.core.InstanceClient
import app.tallybadger.companion.data.CaptureDatabase
import app.tallybadger.companion.data.KeystorePairingStorage
import app.tallybadger.companion.data.RoomCaptureStore
import app.tallybadger.companion.logic.PairingService
import app.tallybadger.companion.sync.AppInstaller
import app.tallybadger.companion.sync.SyncRunner
import app.tallybadger.companion.sync.SyncScheduler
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

class CompanionApp : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
    }
}
