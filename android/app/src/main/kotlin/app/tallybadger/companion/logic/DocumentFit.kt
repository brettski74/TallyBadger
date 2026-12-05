package app.tallybadger.companion.logic

import app.tallybadger.companion.core.PdfCompressor

sealed interface FitResult {
    /** [pdf] is ready to store: the original, or a compressed copy within the limit. */
    class Fits(val pdf: ByteArray) : FitResult

    data class TooLarge(val message: String) : FitResult
}

/** Checks a freshly scanned PDF against the upload limit read at last sync, while the paper is still at hand. */
object DocumentFit {
    const val RETAKE_MESSAGE = "This document is too large to upload even after compression. Retake the photo with fewer pages."

    /** With no [limitBytes] yet (never synced) the PDF is kept as is; sync time handles it then. */
    fun check(pdf: ByteArray, limitBytes: Long?, compressor: PdfCompressor): FitResult {
        if (limitBytes == null || pdf.size <= limitBytes) return FitResult.Fits(pdf)
        val smaller = compressor.compress(pdf, limitBytes)
        return if (smaller == null || smaller.size > limitBytes) FitResult.TooLarge(RETAKE_MESSAGE) else FitResult.Fits(smaller)
    }
}
