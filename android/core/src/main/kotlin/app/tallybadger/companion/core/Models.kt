package app.tallybadger.companion.core

import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate

enum class PaymentKind(val wire: String) {
    UNPAID("unpaid"),
    CARD_OR_TRANSFER("card_or_transfer"),
    CASH("cash"),
}

enum class CaptureStatus(val wire: String) {
    PENDING_REVIEW("pending_review"),
    POSTED("posted"),
    DISCARDED("discarded"),
    ;

    /** Posted and discarded Captures never change again, so there is nothing left to look up. */
    val isFinal: Boolean get() = this != PENDING_REVIEW

    companion object {
        fun fromWire(value: String): CaptureStatus =
            entries.firstOrNull { it.wire == value } ?: throw ProtocolException("unknown capture status '$value'")
    }
}

enum class InstanceKind { PROD, UAT, OTHER }

data class InstanceInfo(val name: String, val kind: InstanceKind, val release: String)

data class ReviewReason(val code: String, val message: String)

data class Account(val id: Long, val name: String, val type: String, val isActive: Boolean)

data class Party(val id: Long, val name: String, val role: String, val isActive: Boolean, val defaultExpenseAccountId: Long?)

/** What the owner entered on the phone for one Bill, as sent in the `details` part of `POST /captures`. */
data class CaptureDraft(
    val clientId: String,
    val partyId: Long?,
    val partyName: String?,
    val expenseAccountId: Long,
    val amount: BigDecimal,
    val billDate: LocalDate,
    val dueDate: LocalDate?,
    val summary: String,
    val externalReference: String?,
    val paymentKind: PaymentKind,
    val cashAccountId: Long?,
    val capturedAt: Instant,
    val pageCount: Int?,
)

/** The Instance's answer to an upload: 201 when stored now, 200 when this `client_id` was already known. */
data class UploadReceipt(
    val clientId: String,
    val status: CaptureStatus,
    val reviewReasons: List<ReviewReason>,
    val created: Boolean,
)

data class CaptureStatusEntry(val status: CaptureStatus, val reviewReasons: List<ReviewReason>)

/** The Instance's answer broke the protocol (unexpected JSON); treated like an unreachable Instance. */
class ProtocolException(message: String) : RuntimeException(message)
