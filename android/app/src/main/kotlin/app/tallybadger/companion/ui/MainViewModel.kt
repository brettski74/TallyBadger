package app.tallybadger.companion.ui

import android.app.Application
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import app.tallybadger.companion.BuildConfig
import app.tallybadger.companion.CompanionApp
import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.ReferenceCache
import app.tallybadger.companion.core.SyncOutcome
import app.tallybadger.companion.core.SyncState
import app.tallybadger.companion.data.CaptureEntity
import app.tallybadger.companion.data.PdfRenderCompressor
import app.tallybadger.companion.data.StateCodec
import app.tallybadger.companion.logic.AppUpdate
import app.tallybadger.companion.logic.ApkPolicy
import app.tallybadger.companion.logic.AppVersion
import app.tallybadger.companion.logic.DownloadPlan
import app.tallybadger.companion.logic.FailureText
import app.tallybadger.companion.logic.CaptureForm
import app.tallybadger.companion.logic.DocumentFit
import app.tallybadger.companion.logic.FitResult
import app.tallybadger.companion.logic.FormField
import app.tallybadger.companion.logic.FormResult
import app.tallybadger.companion.logic.Paired
import app.tallybadger.companion.logic.PairOutcome
import app.tallybadger.companion.logic.QrContent
import app.tallybadger.companion.sync.DownloadResult
import app.tallybadger.companion.sync.SyncScheduler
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
    private val container = (app as CompanionApp).container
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
            it.errors = it.errors - FormField.DOCUMENT
        }
    }

    fun saveEditor() {
        val model = editor ?: return
        when (val result = CaptureForm.validate(model.toInput(), model.clientId, model.capturedAt)) {
            is FormResult.Invalid -> model.errors = result.errors
            is FormResult.Valid -> viewModelScope.launch(Dispatchers.IO) {
                var pdf = model.pdf
                if (pdf != null) {
                    val compressor = PdfRenderCompressor(getApplication<Application>().cacheDir)
                    when (val fit = DocumentFit.check(pdf, cache.value?.uploadLimitBytes, compressor)) {
                        is FitResult.Fits -> pdf = fit.pdf
                        is FitResult.TooLarge -> {
                            model.errors = mapOf(FormField.DOCUMENT to fit.message)
                            return@launch
                        }
                    }
                }
                store.save(result.draft, pdf)
                editor = null
                if (paired.value != null) SyncScheduler.syncSoon(getApplication())
            }
        }
    }

    fun delete(clientId: String) {
        viewModelScope.launch(Dispatchers.IO) { store.delete(clientId) }
    }

    /** An unpaired download waiting for the owner to confirm its host. */
    val pendingDownload = MutableStateFlow<DownloadPlan.NeedsConfirmation?>(null)

    fun cancelDownload() {
        pendingDownload.value = null
    }

    fun confirmDownload() {
        val pending = pendingDownload.value ?: return
        pendingDownload.value = null
        updateApp(pending.url, confirmed = true)
    }

    /** Update app: from the paired Instance when [url] is null, or from a scanned download link. */
    fun updateApp(url: String?, confirmed: Boolean = false) = launchBusy("Downloading the app...") {
        val pairing = paired.value?.pairing
        val source = url ?: pairing?.let(AppUpdate::apkUrl)
        if (source == null) {
            message.value = "Scan the download code, or pair first."
            return@launchBusy
        }
        when (val plan = ApkPolicy.plan(source, pairing, confirmed)) {
            is DownloadPlan.NeedsConfirmation -> pendingDownload.value = plan
            else -> when (val result = container.installer.download(plan, pairing?.sha256)) {
                DownloadResult.CertificateChanged -> {
                    val state = store.loadSyncState()
                    store.saveSyncState(state.copy(lastFailure = ApiError.CertificateChanged))
                    message.value = FailureText.of(ApiError.CertificateChanged)
                }
                is DownloadResult.Failed -> {
                    message.value = result.message
                    if (result.openInBrowser) container.installer.openInBrowser(source)
                }
                is DownloadResult.Ready -> if (!container.installer.install(result.apk)) {
                    message.value = "Allow this app to install updates, then tap Update app again."
                }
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
