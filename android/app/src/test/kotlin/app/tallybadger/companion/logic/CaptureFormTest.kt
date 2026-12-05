package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Account
import app.tallybadger.companion.core.PaymentKind
import app.tallybadger.companion.core.Party
import app.tallybadger.companion.core.ReferenceCache
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue

class CaptureFormTest {
    private val now = Instant.parse("2026-12-05T01:00:00Z")
    private val today = LocalDate.parse("2026-12-05")

    private fun valid() = CaptureInput(
        partyId = 7, partyName = "", expenseAccountId = 20, amount = "123.40", billDate = today, dueDate = null,
        summary = "Pipes", externalReference = "", paymentKind = PaymentKind.UNPAID, cashAccountId = null,
        pageCount = 2,
    )

    private fun invalid(input: CaptureInput) =
        assertIs<FormResult.Invalid>(CaptureForm.validate(input, "id-1", now)).errors

    @Test
    fun `a complete form becomes a draft with trimmed text and blank options as null`() {
        val result = assertIs<FormResult.Valid>(
            CaptureForm.validate(valid().copy(summary = "  Pipes ", externalReference = "  "), "id-1", now),
        )
        val d = result.draft
        assertEquals("id-1", d.clientId)
        assertEquals(7L, d.partyId)
        assertEquals(null, d.partyName)
        assertEquals(BigDecimal("123.40"), d.amount)
        assertEquals("Pipes", d.summary)
        assertEquals(null, d.externalReference)
        assertEquals(now, d.capturedAt)
        assertEquals(2, d.pageCount)
    }

    @Test
    fun `a typed party name is sent instead of an id`() {
        val d = assertIs<FormResult.Valid>(
            CaptureForm.validate(valid().copy(partyId = null, partyName = " New Roofing Co "), "id-1", now),
        ).draft
        assertEquals(null, d.partyId)
        assertEquals("New Roofing Co", d.partyName)
    }

    @Test
    fun `a party is required`() {
        assertTrue(FormField.PARTY in invalid(valid().copy(partyId = null, partyName = " ")))
    }

    @Test
    fun `a chosen party wins over typed text`() {
        val d = assertIs<FormResult.Valid>(CaptureForm.validate(valid().copy(partyName = "Typed"), "id-1", now)).draft
        assertEquals(7L, d.partyId)
        assertEquals(null, d.partyName)
    }

    @Test
    fun `amount must be positive money with at most two decimals`() {
        for (bad in listOf("", "abc", "0", "-5", "1.234", "1,5")) {
            assertTrue(FormField.AMOUNT in invalid(valid().copy(amount = bad)), "'$bad' should be refused")
        }
        assertIs<FormResult.Valid>(CaptureForm.validate(valid().copy(amount = "12"), "id-1", now))
    }

    @Test
    fun `required fields are checked together`() {
        val errors = invalid(valid().copy(expenseAccountId = null, summary = " ", billDate = null, pageCount = 0))
        assertEquals(
            setOf(FormField.EXPENSE_ACCOUNT, FormField.SUMMARY, FormField.BILL_DATE, FormField.DOCUMENT),
            errors.keys,
        )
    }

    @Test
    fun `due date cannot precede the bill date`() {
        assertTrue(FormField.DUE_DATE in invalid(valid().copy(dueDate = today.minusDays(1))))
        assertIs<FormResult.Valid>(CaptureForm.validate(valid().copy(dueDate = today), "id-1", now))
    }

    @Test
    fun `cash needs a cash account and other kinds drop it`() {
        assertTrue(FormField.CASH_ACCOUNT in invalid(valid().copy(paymentKind = PaymentKind.CASH)))
        val cash = assertIs<FormResult.Valid>(
            CaptureForm.validate(valid().copy(paymentKind = PaymentKind.CASH, cashAccountId = 5), "id-1", now),
        ).draft
        assertEquals(5L, cash.cashAccountId)
        val card = assertIs<FormResult.Valid>(
            CaptureForm.validate(
                valid().copy(paymentKind = PaymentKind.CARD_OR_TRANSFER, cashAccountId = 5), "id-1", now,
            ),
        ).draft
        assertEquals(null, card.cashAccountId)
    }

    private val cache = ReferenceCache(
        accounts = listOf(
            Account(1, "Plumbing", "expense", true),
            Account(2, "Old expense", "expense", false),
            Account(3, "Till", "asset", true),
            Account(4, "Rent income", "income", true),
        ),
        parties = listOf(
            Party(1, "Acme", "supplier", true, null),
            Party(2, "Gone", "supplier", false, null),
        ),
        uploadLimitBytes = 1000, refreshedAt = now,
    )

    @Test
    fun `pickers list active entries plus the one already saved`() {
        assertEquals(listOf(1L), CaptureForm.expenseAccounts(cache, current = null).map { it.id })
        assertEquals(listOf(1L, 2L), CaptureForm.expenseAccounts(cache, current = 2).map { it.id })
        assertEquals(listOf(3L), CaptureForm.cashAccounts(cache, current = null).map { it.id })
        assertEquals(listOf(1L, 2L), CaptureForm.parties(cache, current = 2).map { it.id })
        assertEquals(listOf(1L), CaptureForm.parties(cache, current = null).map { it.id })
    }
}
