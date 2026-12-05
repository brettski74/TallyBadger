package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Account
import app.tallybadger.companion.core.CaptureDraft
import app.tallybadger.companion.core.PaymentKind
import app.tallybadger.companion.core.Party
import app.tallybadger.companion.core.ReferenceCache
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate

/** What the owner has entered so far; strings are raw text from the form. */
data class CaptureInput(
    val partyId: Long?,
    val partyName: String,
    val expenseAccountId: Long?,
    val amount: String,
    val billDate: LocalDate?,
    val dueDate: LocalDate?,
    val summary: String,
    val externalReference: String,
    val paymentKind: PaymentKind,
    val cashAccountId: Long?,
    val pageCount: Int?,
)

enum class FormField { PARTY, EXPENSE_ACCOUNT, AMOUNT, BILL_DATE, DUE_DATE, SUMMARY, CASH_ACCOUNT, DOCUMENT }

sealed interface FormResult {
    data class Valid(val draft: CaptureDraft) : FormResult
    data class Invalid(val errors: Map<FormField, String>) : FormResult
}

/** Checks a Capture before it is saved, while the paper is still in front of the owner. */
object CaptureForm {
    private val MONEY = Regex("""\d+(\.\d{1,2})?""")

    fun validate(input: CaptureInput, clientId: String, capturedAt: Instant): FormResult {
        val errors = linkedMapOf<FormField, String>()
        val partyName = input.partyName.trim()
        if (input.partyId == null && partyName.isEmpty()) {
            errors[FormField.PARTY] = "Pick a party or type a new name"
        }
        if (input.expenseAccountId == null) errors[FormField.EXPENSE_ACCOUNT] = "Pick an expense account"
        val amount = input.amount.trim().takeIf { MONEY.matches(it) }?.let(::BigDecimal)
        if (amount == null || amount.signum() <= 0) errors[FormField.AMOUNT] = "Enter an amount above zero, like 123.45"
        if (input.billDate == null) errors[FormField.BILL_DATE] = "Enter the bill date"
        if (input.dueDate != null && input.billDate != null && input.dueDate.isBefore(input.billDate)) {
            errors[FormField.DUE_DATE] = "The due date can't be before the bill date"
        }
        if (input.summary.isBlank()) errors[FormField.SUMMARY] = "Enter a short summary"
        if (input.paymentKind == PaymentKind.CASH && input.cashAccountId == null) {
            errors[FormField.CASH_ACCOUNT] = "Pick the cash account it was paid from"
        }
        if ((input.pageCount ?: 0) <= 0) errors[FormField.DOCUMENT] = "Scan the bill first"
        if (errors.isNotEmpty()) return FormResult.Invalid(errors)

        return FormResult.Valid(
            CaptureDraft(
                clientId = clientId,
                partyId = input.partyId,
                partyName = if (input.partyId == null) partyName else null,
                expenseAccountId = input.expenseAccountId!!,
                amount = amount!!,
                billDate = input.billDate!!,
                dueDate = input.dueDate,
                summary = input.summary.trim(),
                externalReference = input.externalReference.trim().ifEmpty { null },
                paymentKind = input.paymentKind,
                cashAccountId = if (input.paymentKind == PaymentKind.CASH) input.cashAccountId else null,
                capturedAt = capturedAt,
                pageCount = input.pageCount,
            ),
        )
    }

    // Pickers show every active entry plus the one already saved, so an edit never loses its value.
    fun expenseAccounts(cache: ReferenceCache?, current: Long?): List<Account> =
        accounts(cache, "expense", current)

    fun cashAccounts(cache: ReferenceCache?, current: Long?): List<Account> = accounts(cache, "asset", current)

    fun parties(cache: ReferenceCache?, current: Long?): List<Party> =
        cache?.parties.orEmpty().filter { it.isActive || it.id == current }

    private fun accounts(cache: ReferenceCache?, type: String, current: Long?): List<Account> =
        cache?.accounts.orEmpty().filter { it.type == type && (it.isActive || it.id == current) }
}
