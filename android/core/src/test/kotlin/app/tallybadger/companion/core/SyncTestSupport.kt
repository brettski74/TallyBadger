package app.tallybadger.companion.core

import java.math.BigDecimal
import java.time.Clock
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset

class MutableClock(start: Instant) : Clock() {
    private var now = start
    override fun getZone() = ZoneOffset.UTC
    override fun withZone(zone: java.time.ZoneId?) = this
    override fun instant(): Instant = now
    fun advance(by: Duration) { now = now.plus(by) }
}

fun draft(id: String, capturedAt: Instant, pageCount: Int? = 1) = CaptureDraft(
    clientId = id, partyId = 7, partyName = null, expenseAccountId = 12, amount = BigDecimal("10.00"),
    billDate = LocalDate.of(2026, 11, 30), dueDate = null, summary = "Bill $id", externalReference = null,
    paymentKind = PaymentKind.UNPAID, cashAccountId = null, capturedAt = capturedAt, pageCount = pageCount,
)

/** An in-memory [CaptureStore] standing in for the shell's on-device database. */
class InMemoryCaptureStore : CaptureStore {
    class Row(val draft: CaptureDraft, var document: ByteArray?) {
        var state = LocalState.WAITING
        var status: CaptureStatus? = null
        var reasons: List<ReviewReason> = emptyList()
        var uploadedAt: Instant? = null
        var blockedMessage: String? = null
    }

    val rows = LinkedHashMap<String, Row>()
    private var cache: ReferenceCache? = null
    private var syncState = SyncState()

    fun add(draft: CaptureDraft, document: ByteArray? = "%PDF-${draft.clientId}".toByteArray()) {
        rows[draft.clientId] = Row(draft, document)
    }

    fun row(id: String) = rows.getValue(id)

    override fun waiting() = rows.values.filter { it.state == LocalState.WAITING }.map { it.draft }.reversed()
    override fun document(clientId: String) = rows[clientId]?.document
    override fun replaceDocument(clientId: String, pdf: ByteArray) { row(clientId).document = pdf }

    override fun markUploaded(clientId: String, receipt: UploadReceipt, at: Instant) = row(clientId).run {
        state = LocalState.UPLOADED; status = receipt.status; reasons = receipt.reviewReasons
        uploadedAt = at; document = null
    }

    override fun markBlocked(clientId: String, state: LocalState, message: String) = row(clientId).run {
        this.state = state; blockedMessage = message
    }

    override fun uploadedAwaitingFinalStatus() =
        rows.values.filter { it.state == LocalState.UPLOADED && it.status?.isFinal == false }.map { it.draft.clientId }

    override fun updateStatus(clientId: String, entry: CaptureStatusEntry) = row(clientId).run {
        status = entry.status; reasons = entry.reviewReasons
    }

    override fun purgeUploadedBefore(cutoff: Instant) {
        rows.values.removeIf { it.state == LocalState.UPLOADED && it.uploadedAt!! < cutoff }
    }

    override fun loadCache() = cache
    override fun saveCache(cache: ReferenceCache) { this.cache = cache }
    override fun loadSyncState() = syncState
    override fun saveSyncState(state: SyncState) { syncState = state }
}
