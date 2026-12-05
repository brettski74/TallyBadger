package app.tallybadger.companion.logic

import app.tallybadger.companion.core.InvalidPairingException
import app.tallybadger.companion.core.Pairing
import java.net.URI

/** What a scanned QR code holds: the pairing payload, or the link to download the app. */
sealed interface QrContent {
    data class PairingCode(val pairing: Pairing) : QrContent

    data class DownloadLink(val url: String) : QrContent

    /** [reason] is safe to show: it never contains the API key. */
    data class Unknown(val reason: String) : QrContent

    companion object {
        fun classify(text: String): QrContent {
            val trimmed = text.trim()
            if (trimmed.startsWith("{")) {
                return try {
                    PairingCode(Pairing.parse(trimmed))
                } catch (e: InvalidPairingException) {
                    Unknown(e.message ?: "This is not a pairing code")
                }
            }
            val uri = try {
                URI(trimmed)
            } catch (_: Exception) {
                null
            }
            if (uri != null && uri.scheme == "https" && !uri.host.isNullOrBlank() &&
                uri.path?.trimEnd('/') == AppUpdate.APK_PATH
            ) {
                return DownloadLink(trimmed)
            }
            return Unknown("This is not a TallyBadger pairing or download code")
        }
    }
}
