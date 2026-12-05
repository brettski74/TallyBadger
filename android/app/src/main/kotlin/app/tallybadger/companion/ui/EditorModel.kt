package app.tallybadger.companion.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import app.tallybadger.companion.core.CaptureDraft
import app.tallybadger.companion.core.PaymentKind
import app.tallybadger.companion.logic.CaptureInput
import app.tallybadger.companion.logic.FormField
import java.time.Instant
import java.time.LocalDate

/** The Capture form's state. [pdf] is set only when the owner has just scanned (or rescanned) the Bill. */
class EditorModel(val clientId: String, val capturedAt: Instant, initial: CaptureDraft?, val isNew: Boolean) {
    var partyId by mutableStateOf(initial?.partyId)
    var partyName by mutableStateOf(initial?.partyName.orEmpty())
    var expenseAccountId by mutableStateOf(initial?.expenseAccountId)
    var amount by mutableStateOf(initial?.amount?.toPlainString().orEmpty())
    var billDate by mutableStateOf<LocalDate?>(initial?.billDate ?: LocalDate.now())
    var dueDate by mutableStateOf(initial?.dueDate)
    var summary by mutableStateOf(initial?.summary.orEmpty())
    var externalReference by mutableStateOf(initial?.externalReference.orEmpty())
    var paymentKind by mutableStateOf(initial?.paymentKind ?: PaymentKind.UNPAID)
    var cashAccountId by mutableStateOf(initial?.cashAccountId)
    var pageCount by mutableStateOf(if (initial == null) null else initial.pageCount ?: 1)
    var pdf: ByteArray? = null
    var errors by mutableStateOf<Map<FormField, String>>(emptyMap())

    fun toInput() = CaptureInput(
        partyId = partyId, partyName = partyName, expenseAccountId = expenseAccountId, amount = amount,
        billDate = billDate, dueDate = dueDate, summary = summary, externalReference = externalReference,
        paymentKind = paymentKind, cashAccountId = cashAccountId, pageCount = pageCount,
    )
}
