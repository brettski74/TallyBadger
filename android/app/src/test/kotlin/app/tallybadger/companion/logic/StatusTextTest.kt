package app.tallybadger.companion.logic

import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.CaptureStatus
import app.tallybadger.companion.core.LocalState
import app.tallybadger.companion.core.SyncOutcome
import app.tallybadger.companion.core.SyncReport
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class StatusTextTest {
    @Test
    fun `history status combines the local state and the Instance's status`() {
        assertEquals(HistoryStatus.WAITING, HistoryStatus.of(LocalState.WAITING, null))
        assertEquals(HistoryStatus.NEEDS_RETAKE, HistoryStatus.of(LocalState.NEEDS_RETAKE, null))
        assertEquals(HistoryStatus.REFUSED, HistoryStatus.of(LocalState.REJECTED, null))
        assertEquals(HistoryStatus.UPLOADED, HistoryStatus.of(LocalState.UPLOADED, null))
        assertEquals(HistoryStatus.POSTED, HistoryStatus.of(LocalState.UPLOADED, CaptureStatus.POSTED))
        assertEquals(HistoryStatus.IN_REVIEW, HistoryStatus.of(LocalState.UPLOADED, CaptureStatus.PENDING_REVIEW))
        assertEquals(HistoryStatus.DISCARDED, HistoryStatus.of(LocalState.UPLOADED, CaptureStatus.DISCARDED))
    }

    @Test
    fun `only waiting and blocked Captures can still be edited`() {
        assertTrue(HistoryStatus.WAITING.editable)
        assertTrue(HistoryStatus.NEEDS_RETAKE.editable)
        assertTrue(HistoryStatus.REFUSED.editable)
        assertEquals(false, HistoryStatus.POSTED.editable)
        assertEquals(false, HistoryStatus.IN_REVIEW.editable)
    }

    private fun report(uploaded: Int, review: Int) =
        SyncReport(SyncOutcome.Reached, uploaded = uploaded, sentToReview = review)

    @Test
    fun `no notification when nothing was uploaded`() {
        assertNull(SyncNotice.of(report(0, 0)))
        assertNull(SyncNotice.of(SyncReport(SyncOutcome.Failed(ApiError.KeyRevoked))))
    }

    @Test
    fun `notification counts uploads and review`() {
        assertEquals("1 Capture uploaded", SyncNotice.of(report(1, 0)))
        assertEquals("3 Captures uploaded", SyncNotice.of(report(3, 0)))
        assertEquals("3 Captures uploaded, 1 needs review on the desktop", SyncNotice.of(report(3, 1)))
        assertEquals("2 Captures uploaded, 2 need review on the desktop", SyncNotice.of(report(2, 2)))
    }

    @Test
    fun `failures are described for the owner`() {
        assertTrue(FailureText.of(ApiError.CertificateChanged).contains("pair again", ignoreCase = true))
        assertTrue(FailureText.of(ApiError.KeyRevoked).contains("pair again", ignoreCase = true))
        assertTrue(FailureText.of(ApiError.Unreachable("timeout")).contains("not home", ignoreCase = true))
        assertTrue(FailureText.of(ApiError.ServerError(503)).contains("503"))
        assertTrue(FailureText.of(ApiError.Rejected(422, "bad")).contains("bad"))
        assertTrue(FailureText.of(ApiError.Forbidden).contains("permission", ignoreCase = true))
    }

    @Test
    fun `failures survive being stored`() {
        val all = listOf(
            ApiError.CertificateChanged, ApiError.KeyRevoked, ApiError.Forbidden, ApiError.Unreachable("a:b"),
            ApiError.Rejected(422, "x: y"), ApiError.ServerError(500),
        )
        for (e in all) assertEquals(e, ApiErrorCodec.decode(ApiErrorCodec.encode(e)))
        assertNull(ApiErrorCodec.decode(null))
        assertNull(ApiErrorCodec.decode("garbage"))
    }
}
