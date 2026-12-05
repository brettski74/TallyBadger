package app.tallybadger.companion.core

import java.time.Instant

/** Where a Capture is on the phone. Everything but [UPLOADED] is still editable and deletable. */
enum class LocalState {
    /** Saved, queued for upload. */
    WAITING,

    /** The PDF is over the Instance's upload limit even after compression: retake with fewer pages. */
    NEEDS_RETAKE,

    /** The Instance refused the details (4xx): the owner must correct them before it is sent again. */
    REJECTED,

    /** The Instance confirmed it holds the Capture; the image is gone from the phone. */
    UPLOADED,
}

/** The Instance's pick lists and upload limit as of [refreshedAt]. */
data class ReferenceCache(
    val accounts: List<Account>,
    val parties: List<Party>,
    val uploadLimitBytes: Long,
    val refreshedAt: Instant,
)

/** What the app shows about the last contact with the Instance. */
data class SyncState(
    val lastAttemptAt: Instant? = null,
    val lastReachedAt: Instant? = null,
    val lastFailure: ApiError? = null,
)

/**
 * The phone's persistent Capture storage, implemented by the Android shell with an on-device database.
 * Every call is blocking and called from a background thread; each must be atomic on its own.
 */
interface CaptureStore {
    /** Captures in [LocalState.WAITING], in any order. */
    fun waiting(): List<CaptureDraft>

    /** The Capture's PDF, or null when there is none (never saved, or already deleted after upload). */
    fun document(clientId: String): ByteArray?

    fun replaceDocument(clientId: String, pdf: ByteArray)

    /**
     * Records the Instance's confirmation (200 or 201) and, in the same step, deletes the PDF. The engine calls
     * this only after the Instance has answered; it is the only place an image is deleted.
     */
    fun markUploaded(clientId: String, receipt: UploadReceipt, at: Instant)

    /** Moves a Capture to [LocalState.NEEDS_RETAKE] or [LocalState.REJECTED], keeping its PDF. */
    fun markBlocked(clientId: String, state: LocalState, message: String)

    /** Client ids uploaded but still `pending_review`: the only ones whose status can still change. */
    fun uploadedAwaitingFinalStatus(): List<String>

    fun updateStatus(clientId: String, entry: CaptureStatusEntry)

    /** Forgets uploaded Captures (history) whose upload was before [cutoff]. */
    fun purgeUploadedBefore(cutoff: Instant)

    fun loadCache(): ReferenceCache?

    fun saveCache(cache: ReferenceCache)

    fun loadSyncState(): SyncState

    fun saveSyncState(state: SyncState)
}

/** Shrinks a PDF (re-encoding its images) to fit the Instance's upload limit; the shell supplies the real one. */
fun interface PdfCompressor {
    /** Returns a PDF of at most [maxBytes], or null when it cannot be made small enough. */
    fun compress(pdf: ByteArray, maxBytes: Long): ByteArray?
}
