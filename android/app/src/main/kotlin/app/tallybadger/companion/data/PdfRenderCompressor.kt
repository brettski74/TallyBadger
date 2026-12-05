package app.tallybadger.companion.data

import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import app.tallybadger.companion.core.PdfCompressor
import app.tallybadger.companion.logic.JpegPage
import app.tallybadger.companion.logic.JpegPdf
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * Shrinks a PDF by drawing each page again as a smaller JPEG, trying lower resolution and quality until the
 * result fits. Gives up (null) when even the smallest setting is too big, and the owner is asked to retake.
 */
class PdfRenderCompressor(private val workDir: File) : PdfCompressor {
    override fun compress(pdf: ByteArray, maxBytes: Long): ByteArray? {
        val source = File.createTempFile("compress", ".pdf", workDir)
        try {
            source.writeBytes(pdf)
            for ((dpi, quality) in STEPS) {
                val candidate = rebuild(source, dpi, quality)
                if (candidate.size <= maxBytes) return candidate
            }
            return null
        } finally {
            source.delete()
        }
    }

    private fun rebuild(source: File, dpi: Int, quality: Int): ByteArray {
        ParcelFileDescriptor.open(source, ParcelFileDescriptor.MODE_READ_ONLY).use { fd ->
            PdfRenderer(fd).use { renderer ->
                val pages = (0 until renderer.pageCount).map { index ->
                    renderer.openPage(index).use { page ->
                        // PDF points are 1/72 inch.
                        val width = (page.width * dpi / 72f).toInt().coerceAtLeast(1)
                        val height = (page.height * dpi / 72f).toInt().coerceAtLeast(1)
                        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
                        bitmap.eraseColor(Color.WHITE)
                        page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_PRINT)
                        val jpeg = ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.JPEG, quality, it) }
                        bitmap.recycle()
                        JpegPage(jpeg.toByteArray(), width, height)
                    }
                }
                return JpegPdf.build(pages, dpi)
            }
        }
    }

    private companion object {
        /** Resolution (dpi) and JPEG quality, from best to smallest. */
        val STEPS = listOf(150 to 80, 120 to 70, 100 to 60, 72 to 50)
    }
}
