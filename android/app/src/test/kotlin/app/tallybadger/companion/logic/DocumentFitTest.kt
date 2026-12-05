package app.tallybadger.companion.logic

import app.tallybadger.companion.core.PdfCompressor
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertSame
import kotlin.test.assertTrue

class DocumentFitTest {
    private class Recording(val result: ByteArray?) : PdfCompressor {
        var calls = 0
        override fun compress(pdf: ByteArray, maxBytes: Long): ByteArray? { calls++; return result }
    }

    @Test
    fun `a document within the limit is kept untouched`() {
        val c = Recording(null)
        val pdf = ByteArray(100)
        assertSame(pdf, (DocumentFit.check(pdf, 100, c) as FitResult.Fits).pdf)
        assertEquals(0, c.calls)
    }

    @Test
    fun `with no cached limit the document is kept and left for sync`() {
        val c = Recording(null)
        assertTrue(DocumentFit.check(ByteArray(10_000), null, c) is FitResult.Fits)
        assertEquals(0, c.calls)
    }

    @Test
    fun `an oversized document is replaced by its compressed copy`() {
        val small = ByteArray(50)
        assertSame(small, (DocumentFit.check(ByteArray(500), 100, Recording(small)) as FitResult.Fits).pdf)
    }

    @Test
    fun `a document that still does not fit asks for a retake`() {
        assertEquals(FitResult.TooLarge(DocumentFit.RETAKE_MESSAGE), DocumentFit.check(ByteArray(500), 100, Recording(null)))
        assertTrue(DocumentFit.check(ByteArray(500), 100, Recording(ByteArray(200))) is FitResult.TooLarge)
    }
}
