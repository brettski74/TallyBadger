package app.tallybadger.capture.ui

import android.app.Application
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import app.tallybadger.capture.BuildConfig
import app.tallybadger.capture.CaptureApp
import app.tallybadger.capture.core.ReferenceCache
import app.tallybadger.capture.core.SyncOutcome
import app.tallybadger.capture.core.SyncState
import app.tallybadger.capture.data.CaptureEntity
import app.tallybadger.capture.data.StateCodec
import app.tallybadger.capture.logic.AppUpdate
import app.tallybadger.capture.logic.AppVersion
import app.tallybadger.capture.logic.FailureText
import app.tallybadger.capture.logic.CaptureForm
import app.tallybadger.capture.logic.FormResult
import app.tallybadger.capture.logic.Paired
import app.tallybadger.capture.logic.PairOutcome
import app.tallybadger.capture.logic.QrContent
import app.tallybadger.capture.sync.DownloadResult
import app.tallybadger.capture.sync.SyncScheduler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.Instant
import java.util.UUID

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val container = (app as CaptureApp).container
    private val store = container.store

    val installed = AppVersion(BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE)

    val paired = MutableStateFlow<Paired?>(null)

    val captures: StateFlow<List<CaptureEntity>> =
        store.observeAll().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    val cache: StateFlow<ReferenceCache?> = store.observeCache()
        .map { it?.let(StateCodec::decodeCache) }.stateIn(viewModelScope, SharingStarted.Eagerly, null)

    val syncState: StateFlow<SyncState> = store.observeSyncState()
        .map { it?.let(StateCodec::decodeSyncState) ?: SyncState() }
        .stateIn(viewModelScope, SharingStarted.Eagerly, SyncState())

    /** The newer app the Instance offers, or null when it offers none or none newer. */
    val updateOffer: StateFlow<AppVersion?> = store.observeOfferedVersion()
        .map { text -> text?.let(AppUpdate::parseVersion)?.takeIf { AppUpdate.isNewer(it, installed) } }
        .stateIn(viewModelScope, SharingStarted.Eagerly, null)

    /** What the app is doing right now ("Syncing..."), or null. */
    val busy = MutableStateFlow<String?>(null)

    /** A one-off message for the owner (an error or a result). */
    val message = MutableStateFlow<String?>(null)

    var editor by mutableStateOf<EditorModel?>(null)
        private set

    init {
        viewModelScope.launch(Dispatchers.IO) {
            paired.value = container.pairings.load()
            if (paired.value != null) {
                SyncScheduler.ensurePeriodic(getApplication())
                SyncScheduler.syncSoon(getApplication())
            }
        }
    }

    fun dismissMessage() {
        message.value = null
    }

    fun pair(qrText: String) = launchBusy("Pairing...") {
        when (val outcome = container.pairingService.pair(qrText)) {
            is PairOutcome.Failed -> message.value = outcome.message
            is PairOutcome.Paired -> {
                paired.value = container.pairings.load()
                SyncScheduler.ensurePeriodic(getApplication())
                runSync(manual = true)
            }
        }
    }

    fun unpair() = launchBusy(null) {
        container.pairingService.unpair()
        paired.value = null
    }

    fun syncNow() = launchBusy("Syncing...") { runSync(manual = true) }

    private fun runSync(manual: Boolean) {
        val report = container.syncRunner.run(manual) ?: return
        paired.value = container.pairings.load()
        val outcome = report.outcome
        if (outcome is SyncOutcome.Failed) message.value = FailureText.of(outcome.error)
        else if (report.blocked > 0) message.value = "${report.blocked} Capture(s) need your attention."
    }

    fun startEditor(clientId: String?) {
        if (clientId == null) {
            editor = EditorModel(UUID.randomUUID().toString(), Instant.now(), null, isNew = true)
            return
        }
        viewModelScope.launch(Dispatchers.IO) {
            val row = store.get(clientId) ?: return@launch
            editor = EditorModel(clientId, Instant.ofEpochMilli(row.capturedAt), row.toDraft(), isNew = false)
        }
    }

    fun closeEditor() {
        editor = null
    }

    fun onScanned(pdf: ByteArray, pageCount: Int) {
        editor?.let {
            it.pdf = pdf
            it.pageCount = pageCount
            it.errors = it.errors - app.tallybadger.capture.logic.FormField.DOCUMENT
        }
    }

    fun saveEditor() {
        val model = editor ?: return
        when (val result = CaptureForm.validate(model.toInput(), model.clientId, model.capturedAt)) {
            is FormResult.Invalid -> model.errors = result.errors
            is FormResult.Valid -> viewModelScope.launch(Dispatchers.IO) {
                store.save(result.draft, model.pdf)
                editor = null
                if (paired.value != null) SyncScheduler.syncSoon(getApplication())
            }
        }
    }

    fun delete(clientId: String) {
        viewModelScope.launch(Dispatchers.IO) { store.delete(clientId) }
    }

    /** Update app: from the paired Instance when [url] is null, or from a scanned download link. */
    fun updateApp(url: String?) = launchBusy("Downloading the app...") {
        val pairing = paired.value?.pairing
        val source = url ?: pairing?.let(AppUpdate::apkUrl)
        if (source == null) {
            message.value = "Scan the download code, or pair first."
            return@launchBusy
        }
        when (val result = container.installer.download(source, pairing)) {
            is DownloadResult.Failed -> {
                message.value = result.message
                if (result.openInBrowser) container.installer.openInBrowser(source)
            }
            is DownloadResult.Ready -> if (!container.installer.install(result.apk)) {
                message.value = "Allow this app to install updates, then tap Update app again."
            }
        }
    }

    /** A scanned QR code in the Update app flow. */
    fun onUpdateCode(text: String) {
        when (val content = QrContent.classify(text)) {
            is QrContent.DownloadLink -> updateApp(content.url)
            is QrContent.PairingCode -> message.value = "That is a pairing code. Scan the app download code."
            is QrContent.Unknown -> message.value = content.reason
        }
    }

    private fun launchBusy(label: String?, block: suspend () -> Unit) {
        viewModelScope.launch {
            busy.value = label
            try {
                withContext(Dispatchers.IO) { block() }
            } catch (e: Exception) {
                message.value = e.message ?: "Something went wrong"
            } finally {
                busy.value = null
            }
        }
    }
}
