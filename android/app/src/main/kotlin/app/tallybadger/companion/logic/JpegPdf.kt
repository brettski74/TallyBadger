package app.tallybadger.companion.logic

import java.io.ByteArrayOutputStream
import java.util.Locale

class JpegPage(val jpeg: ByteArray, val widthPx: Int, val heightPx: Int)

/**
 * Builds a PDF with one full-page JPEG per page. The JPEGs are embedded as they are (DCTDecode), so the size is
 * what the JPEG encoder produced; that is how the app shrinks a scan to the Instance's upload limit.
 */
object JpegPdf {
    fun build(pages: List<JpegPage>, dpi: Int): ByteArray {
        val out = ByteArrayOutputStream()
        val offsets = ArrayList<Int>()

        fun write(text: String) = out.write(text.toByteArray(Charsets.ISO_8859_1))
        fun begin(number: Int) {
            offsets.add(out.size())
            write("$number 0 obj\n")
        }
        fun points(px: Int) = String.format(Locale.US, "%.2f", px * 72.0 / dpi)

        write("%PDF-1.4\n")
        begin(1)
        write("<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        begin(2)
        write("<< /Type /Pages /Kids [${pages.indices.joinToString(" ") { "${3 + 3 * it} 0 R" }}] /Count ${pages.size} >>\nendobj\n")
        pages.forEachIndexed { i, page ->
            val pageObj = 3 + 3 * i
            val w = points(page.widthPx)
            val h = points(page.heightPx)
            begin(pageObj)
            write(
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 $w $h] " +
                    "/Resources << /XObject << /Im0 ${pageObj + 2} 0 R >> >> /Contents ${pageObj + 1} 0 R >>\nendobj\n",
            )
            val content = "q $w 0 0 $h 0 0 cm /Im0 Do Q"
            begin(pageObj + 1)
            write("<< /Length ${content.length} >>\nstream\n$content\nendstream\nendobj\n")
            begin(pageObj + 2)
            write(
                "<< /Type /XObject /Subtype /Image /Width ${page.widthPx} /Height ${page.heightPx} " +
                    "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${page.jpeg.size} >>\nstream\n",
            )
            out.write(page.jpeg)
            write("\nendstream\nendobj\n")
        }
        val xref = out.size()
        write("xref\n0 ${offsets.size + 1}\n0000000000 65535 f \n")
        offsets.forEach { write(String.format(Locale.US, "%010d 00000 n \n", it)) }
        write("trailer\n<< /Size ${offsets.size + 1} /Root 1 0 R >>\nstartxref\n$xref\n%%EOF\n")
        return out.toByteArray()
    }
}
