package app.tallybadger.companion.logic

import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.CaptureStatus
import app.tallybadger.companion.core.LocalState
import app.tallybadger.companion.core.SyncReport

/** The one label a Capture shows in the history list. */
enum class HistoryStatus(val label: String, val editable: Boolean) {
    WAITING("Waiting to upload", true),
    NEEDS_RETAKE("Too large: retake with fewer pages", true),
    REFUSED("Refused by the Instance: fix the details", true),
    UPLOADED("Uploaded", false),
    POSTED("Posted", false),
    IN_REVIEW("In review", false),
    DISCARDED("Discarded", false),
    ;

    companion object {
        fun of(local: LocalState, remote: CaptureStatus?): HistoryStatus = when (local) {
            LocalState.WAITING -> WAITING
            LocalState.NEEDS_RETAKE -> NEEDS_RETAKE
            LocalState.REJECTED -> REFUSED
            LocalState.UPLOADED -> when (remote) {
                CaptureStatus.POSTED -> POSTED
                CaptureStatus.PENDING_REVIEW -> IN_REVIEW
                CaptureStatus.DISCARDED -> DISCARDED
                null -> UPLOADED
            }
        }
    }
}

object SyncNotice {
    /** The notification text for a sync run, or null when nothing was uploaded. */
    fun of(report: SyncReport): String? {
        if (report.uploaded <= 0) return null
        val uploaded = "${report.uploaded} ${if (report.uploaded == 1) "Capture" else "Captures"} uploaded"
        if (report.sentToReview <= 0) return uploaded
        val review = "${report.sentToReview} ${if (report.sentToReview == 1) "needs" else "need"} review on the desktop"
        return "$uploaded, $review"
    }
}

object FailureText {
    fun of(error: ApiError): String = when (error) {
        ApiError.CertificateChanged -> "The Instance's certificate changed. Pair again by scanning a new pairing code."
        ApiError.KeyRevoked -> "The Instance no longer accepts this phone's key. Pair again with a new pairing code."
        ApiError.Forbidden -> "The phone's key lacks a permission the app needs. Create a new key with the phone preset."
        is ApiError.Unreachable -> "Could not reach the Instance. You may be not home yet (${error.message})."
        is ApiError.Rejected -> "The Instance refused the request (${error.status}): ${error.detail}"
        is ApiError.ServerError -> "The Instance had a server error (${error.status}). Try again later."
    }
}

/** Stores an [ApiError] as one line of text, for the last-sync record. */
object ApiErrorCodec {
    fun encode(error: ApiError): String = when (error) {
        ApiError.CertificateChanged -> "cert"
        ApiError.KeyRevoked -> "revoked"
        ApiError.Forbidden -> "forbidden"
        is ApiError.Unreachable -> "unreachable:${error.message}"
        is ApiError.Rejected -> "rejected:${error.status}:${error.detail}"
        is ApiError.ServerError -> "server:${error.status}"
    }

    fun decode(text: String?): ApiError? {
        if (text == null) return null
        val parts = text.split(":", limit = 3)
        return when (parts[0]) {
            "cert" -> ApiError.CertificateChanged
            "revoked" -> ApiError.KeyRevoked
            "forbidden" -> ApiError.Forbidden
            "unreachable" -> ApiError.Unreachable(text.substringAfter(":", ""))
            "rejected" -> parts.getOrNull(1)?.toIntOrNull()?.let { ApiError.Rejected(it, parts.getOrElse(2) { "" }) }
            "server" -> parts.getOrNull(1)?.toIntOrNull()?.let { ApiError.ServerError(it) }
            else -> null
        }
    }
}
