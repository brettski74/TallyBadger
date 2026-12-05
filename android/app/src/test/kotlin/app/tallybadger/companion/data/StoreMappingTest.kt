package app.tallybadger.companion.data

import app.tallybadger.companion.core.Account
import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.CaptureDraft
import app.tallybadger.companion.core.CaptureStatus
import app.tallybadger.companion.core.LocalState
import app.tallybadger.companion.core.PaymentKind
import app.tallybadger.companion.core.Party
import app.tallybadger.companion.core.ReferenceCache
import app.tallybadger.companion.core.ReviewReason
import app.tallybadger.companion.core.SyncState
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class StoreMappingTest {
    private val draft = CaptureDraft(
        clientId = "c-1", partyId = null, partyName = "New Co", expenseAccountId = 20,
        amount = BigDecimal("1234.50"), billDate = LocalDate.parse("2026-12-01"),
        dueDate = LocalDate.parse("2026-12-31"), summary = "Roof", externalReference = "INV-9",
        paymentKind = PaymentKind.CASH, cashAccountId = 3, capturedAt = Instant.parse("2026-12-01T05:06:07Z"),
        pageCount = 3,
    )

    @Test
    fun `a draft survives the database row`() {
        val row = CaptureEntity.from(draft, documentPath = "captures/c-1.pdf")
        assertEquals(draft, row.toDraft())
        assertEquals(LocalState.WAITING, row.localStateValue())
    }

    @Test
    fun `optional fields stay null`() {
        val bare = draft.copy(
            partyId = 4, partyName = null, dueDate = null, externalReference = null,
            paymentKind = PaymentKind.UNPAID, cashAccountId = null, pageCount = null,
        )
        assertEquals(bare, CaptureEntity.from(bare, "x").toDraft())
    }

    @Test
    fun `the amount keeps its exact decimal text`() {
        val row = CaptureEntity.from(draft.copy(amount = BigDecimal("10.10")), "x")
        assertEquals("10.10", row.amount)
        assertEquals(BigDecimal("10.10"), row.toDraft().amount)
    }

    @Test
    fun `an uploaded row shows the Instance's status and reasons`() {
        val row = CaptureEntity.from(draft, "x").uploaded(
            CaptureStatus.PENDING_REVIEW, listOf(ReviewReason("unknown_party", "Party unknown")), Instant.parse("2026-12-02T00:00:00Z"),
        )
        assertEquals(LocalState.UPLOADED, row.localStateValue())
        assertEquals(CaptureStatus.PENDING_REVIEW, row.remoteStatusValue())
        assertEquals(listOf(ReviewReason("unknown_party", "Party unknown")), row.reasons())
        assertNull(row.documentPath)
    }

    @Test
    fun `the pick lists survive storage`() {
        val cache = ReferenceCache(
            accounts = listOf(Account(1, "Plumbing", "expense", true)),
            parties = listOf(Party(2, "Acme", "supplier", false, 1), Party(3, "B", "both", true, null)),
            uploadLimitBytes = 5_000_000, refreshedAt = Instant.parse("2026-12-05T00:00:00Z"),
        )
        assertEquals(cache, StateCodec.decodeCache(StateCodec.encodeCache(cache)))
    }

    @Test
    fun `sync state survives storage including a failure`() {
        val state = SyncState(
            lastAttemptAt = Instant.parse("2026-12-05T00:00:00Z"),
            lastReachedAt = Instant.parse("2026-12-04T00:00:00Z"),
            lastFailure = ApiError.Unreachable("no route"),
        )
        assertEquals(state, StateCodec.decodeSyncState(StateCodec.encodeSyncState(state)))
        assertEquals(SyncState(), StateCodec.decodeSyncState(StateCodec.encodeSyncState(SyncState())))
    }
}
