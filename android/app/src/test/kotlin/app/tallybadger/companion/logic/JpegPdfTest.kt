package app.tallybadger.companion.logic

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class JpegPdfTest {
    private val jpeg = ByteArray(40) { (it * 7).toByte() }

    @Test
    fun `a pdf holds one page per image and a valid cross reference table`() {
        val pdf = JpegPdf.build(listOf(JpegPage(jpeg, 1000, 1500), JpegPage(jpeg, 800, 600)), dpi = 150)
        val text = String(pdf, Charsets.ISO_8859_1)
        assertTrue(text.startsWith("%PDF-1.4"))
        assertEquals(2, Regex("/Type /Page /").findAll(text).count())
        assertTrue(text.contains("/Count 2"))
        assertTrue(text.contains("/MediaBox [0 0 480.00 720.00]"))

        val startxref = Regex("startxref\n(\\d+)").find(text)!!.groupValues[1].toInt()
        assertTrue(text.substring(startxref).startsWith("xref"))
        val entries = Regex("(\\d{10}) 00000 n ").findAll(text.substring(startxref)).map { it.groupValues[1].toInt() }.toList()
        assertEquals(2 + 3 * 2, entries.size)
        entries.forEachIndexed { i, offset ->
            assertTrue(text.substring(offset).startsWith("${i + 1} 0 obj"), "object ${i + 1} at $offset")
        }
    }

    @Test
    fun `the jpeg bytes are embedded untouched`() {
        val pdf = JpegPdf.build(listOf(JpegPage(jpeg, 10, 10)), dpi = 72)
        val at = pdf.indexOfSubarray(jpeg)
        assertTrue(at > 0)
    }

    private fun ByteArray.indexOfSubarray(sub: ByteArray): Int {
        outer@ for (i in 0..size - sub.size) {
            for (j in sub.indices) if (this[i + j] != sub[j]) continue@outer
            return i
        }
        return -1
    }
}
