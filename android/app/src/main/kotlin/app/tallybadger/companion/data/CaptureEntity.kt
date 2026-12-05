package app.tallybadger.companion.data

import androidx.room.Entity
import androidx.room.PrimaryKey
import app.tallybadger.companion.core.CaptureDraft
import app.tallybadger.companion.core.CaptureStatus
import app.tallybadger.companion.core.LocalState
import app.tallybadger.companion.core.PaymentKind
import app.tallybadger.companion.core.ReviewReason
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate

/** One Capture on the phone: what the owner entered plus where it is in its life. Dates are ISO text. */
@Entity(tableName = "captures")
data class CaptureEntity(
    @PrimaryKey val clientId: String,
    val partyId: Long?,
    val partyName: String?,
    val expenseAccountId: Long,
    val amount: String,
    val billDate: String,
    val dueDate: String?,
    val summary: String,
    val externalReference: String?,
    val paymentKind: String,
    val cashAccountId: Long?,
    val capturedAt: Long,
    val pageCount: Int?,
    val localState: String,
    val message: String?,
    val documentPath: String?,
    val remoteStatus: String?,
    val reasonsJson: String?,
    val uploadedAt: Long?,
) {
    fun toDraft() = CaptureDraft(
        clientId = clientId, partyId = partyId, partyName = partyName, expenseAccountId = expenseAccountId,
        amount = BigDecimal(amount), billDate = LocalDate.parse(billDate), dueDate = dueDate?.let(LocalDate::parse),
        summary = summary, externalReference = externalReference,
        paymentKind = PaymentKind.entries.first { it.wire == paymentKind }, cashAccountId = cashAccountId,
        capturedAt = Instant.ofEpochMilli(capturedAt), pageCount = pageCount,
    )

    fun localStateValue(): LocalState = LocalState.valueOf(localState)

    fun remoteStatusValue(): CaptureStatus? = remoteStatus?.let(CaptureStatus::fromWire)

    fun reasons(): List<ReviewReason> = reasonsJson?.let {
        Json.parseToJsonElement(it).jsonArray.map { r ->
            val o = r.jsonObject
            ReviewReason(o["code"]?.jsonPrimitiveText() ?: "", o["message"]?.jsonPrimitiveText() ?: "")
        }
    }.orEmpty()

    /** The Instance confirmed it holds this Capture, so the document path is dropped (the file is deleted too). */
    fun uploaded(status: CaptureStatus, reasons: List<ReviewReason>, at: Instant) = copy(
        localState = LocalState.UPLOADED.name, message = null, documentPath = null,
        remoteStatus = status.wire, reasonsJson = encodeReasons(reasons), uploadedAt = at.toEpochMilli(),
    )

    private fun kotlinx.serialization.json.JsonElement.jsonPrimitiveText() = (this as? JsonPrimitive)?.contentOrNull

    companion object {
        fun from(draft: CaptureDraft, documentPath: String?) = CaptureEntity(
            clientId = draft.clientId, partyId = draft.partyId, partyName = draft.partyName,
            expenseAccountId = draft.expenseAccountId, amount = draft.amount.toPlainString(),
            billDate = draft.billDate.toString(), dueDate = draft.dueDate?.toString(), summary = draft.summary,
            externalReference = draft.externalReference, paymentKind = draft.paymentKind.wire,
            cashAccountId = draft.cashAccountId, capturedAt = draft.capturedAt.toEpochMilli(),
            pageCount = draft.pageCount, localState = LocalState.WAITING.name, message = null,
            documentPath = documentPath, remoteStatus = null, reasonsJson = null, uploadedAt = null,
        )

        fun encodeReasons(reasons: List<ReviewReason>): String = JsonArray(
            reasons.map {
                JsonObject(mapOf("code" to JsonPrimitive(it.code), "message" to JsonPrimitive(it.message)))
            },
        ).toString()
    }
}

/** Small named values (the pick lists, the last sync record) kept as JSON text. */
@Entity(tableName = "state_values")
data class StateValue(@PrimaryKey val name: String, val json: String)
