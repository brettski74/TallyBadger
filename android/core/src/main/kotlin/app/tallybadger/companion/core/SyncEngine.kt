package app.tallybadger.companion.core

import java.time.Clock

sealed interface SyncOutcome {
    /** Everything the run set out to do reached the Instance. */
    data object Reached : SyncOutcome

    /** Nothing was due, so the Instance was not contacted. */
    data object Idle : SyncOutcome

    data class Failed(val error: ApiError) : SyncOutcome
}

data class SyncReport(
    val outcome: SyncOutcome,
    val uploaded: Int = 0,
    /** Of those uploaded, how many the Instance left in Capture review. */
    val sentToReview: Int = 0,
    /** Captures that need the owner (retake, or details the Instance refused). */
    val blocked: Int = 0,
    val cacheRefreshed: Boolean = false,
)

/**
 * Uploads waiting Captures oldest first, refreshes statuses and the pick lists, and records what happened.
 * One run is blocking; the shell calls it from a background worker (Wi-Fi connect, hourly, Sync now).
 */
class SyncEngine(
    private val client: InstanceClient,
    private val store: CaptureStore,
    private val clock: Clock,
    private val compressor: PdfCompressor,
) {
    /** [manual] is Sync now: it always contacts the Instance and always refreshes the pick lists. */
    fun sync(manual: Boolean = false): SyncReport {
        val now = clock.instant()
        store.purgeUploadedBefore(now.minus(SyncSchedule.HISTORY_RETENTION))
        val waiting = store.waiting().sortedWith(compareBy({ it.capturedAt }, { it.clientId }))
        val cacheDue = SyncSchedule.cacheDue(store.loadCache(), now)
        val statusIds = store.uploadedAwaitingFinalStatus()
        val statusDue = SyncSchedule.statusRefreshDue(statusIds.size, store.loadSyncState().lastAttemptAt, now)
        if (!manual && waiting.isEmpty() && !cacheDue && !statusDue) return SyncReport(SyncOutcome.Idle)

        var uploaded = 0
        var sentToReview = 0
        var blocked = 0
        var failure: ApiError? = null
        var reached = false

        for (draft in waiting) {
            val pdf = prepareDocument(draft)
            if (pdf == null) { blocked++; continue }
            when (val result = client.upload(draft, pdf)) {
                is ApiResult.Success -> {
                    reached = true
                    store.markUploaded(draft.clientId, result.value, clock.instant())
                    uploaded++
                    if (result.value.status == CaptureStatus.PENDING_REVIEW) sentToReview++
                }
                is ApiResult.Failure -> when (val error = result.error) {
                    is ApiError.Rejected -> {
                        reached = true
                        store.markBlocked(draft.clientId, LocalState.REJECTED, error.detail)
                        blocked++
                    }
                    else -> { failure = error; break }
                }
            }
        }

        var cacheRefreshed = false
        if (failure == null && (manual || uploaded > 0 || cacheDue)) {
            when (val result = refreshCache()) {
                null -> { cacheRefreshed = true; reached = true }
                else -> failure = result
            }
        }
        if (failure == null && statusIds.isNotEmpty()) {
            failure = refreshStatuses(statusIds)
            if (failure == null) reached = true
        }

        val at = clock.instant()
        val previous = store.loadSyncState()
        store.saveSyncState(
            SyncState(
                lastAttemptAt = at,
                lastReachedAt = if (reached) at else previous.lastReachedAt,
                lastFailure = failure,
            ),
        )
        return SyncReport(
            outcome = failure?.let { SyncOutcome.Failed(it) } ?: SyncOutcome.Reached,
            uploaded = uploaded, sentToReview = sentToReview, blocked = blocked, cacheRefreshed = cacheRefreshed,
        )
    }

    /** The PDF to send, shrunk to the upload limit read at last sync; null (and blocked) if it cannot fit. */
    private fun prepareDocument(draft: CaptureDraft): ByteArray? {
        val pdf = store.document(draft.clientId)
        if (pdf == null) {
            store.markBlocked(draft.clientId, LocalState.REJECTED, "The saved document is missing; retake the photo")
            return null
        }
        val limit = store.loadCache()?.uploadLimitBytes ?: return pdf
        if (pdf.size <= limit) return pdf
        val smaller = compressor.compress(pdf, limit)
        if (smaller == null || smaller.size > limit) {
            store.markBlocked(
                draft.clientId, LocalState.NEEDS_RETAKE,
                "The document is too large to upload even after compression; retake the photo with fewer pages",
            )
            return null
        }
        store.replaceDocument(draft.clientId, smaller)
        return smaller
    }

    private fun refreshCache(): ApiError? {
        val accounts = when (val r = client.accounts()) {
            is ApiResult.Success -> r.value
            is ApiResult.Failure -> return r.error
        }
        val parties = when (val r = client.parties()) {
            is ApiResult.Success -> r.value
            is ApiResult.Failure -> return r.error
        }
        val limit = when (val r = client.uploadLimitBytes()) {
            is ApiResult.Success -> r.value
            is ApiResult.Failure -> return r.error
        }
        store.saveCache(ReferenceCache(accounts, parties, limit, clock.instant()))
        return null
    }

    private fun refreshStatuses(ids: List<String>): ApiError? {
        if (ids.isEmpty()) return null
        return when (val result = client.statuses(ids)) {
            is ApiResult.Failure -> result.error
            is ApiResult.Success -> {
                result.value.forEach { (id, entry) -> store.updateStatus(id, entry) }
                null
            }
        }
    }
}
