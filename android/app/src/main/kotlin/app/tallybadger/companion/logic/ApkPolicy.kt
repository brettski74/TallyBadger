package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Pairing
import java.net.URI

/** Where an app download may come from, and how it is fetched. */
sealed interface DownloadPlan {
    /** The paired Instance's own address: fetched through the pinned client. */
    data class Pinned(val url: String) : DownloadPlan

    /** Unpaired, and the owner has confirmed [host]: fetched with the phone's normal trust. */
    data class Unpinned(val url: String) : DownloadPlan

    /** Unpaired: show [host] and ask the owner before downloading. */
    data class NeedsConfirmation(val url: String, val host: String) : DownloadPlan

    data class Rejected(val message: String) : DownloadPlan
}

object ApkPolicy {
    fun plan(url: String, pairing: Pairing?, confirmed: Boolean): DownloadPlan {
        val host = try {
            URI(url).host?.takeIf { it.isNotBlank() }
        } catch (_: Exception) {
            null
        } ?: return DownloadPlan.Rejected("That is not a valid download link.")
        if (pairing != null) {
            return if (AppUpdate.isPairedInstance(url, pairing)) DownloadPlan.Pinned(url)
            else DownloadPlan.Rejected(
                "This download link is for $host, not the Instance this phone is paired with. " +
                    "Scan the code shown by your own Instance.",
            )
        }
        return if (confirmed) DownloadPlan.Unpinned(url) else DownloadPlan.NeedsConfirmation(url, host)
    }
}

/** What an APK file says about itself, or what is installed. [signers] are SHA-256 hashes of signing certificates. */
data class ApkInfo(val packageName: String, val versionCode: Long, val signers: Set<String>)

object ApkCheck {
    /** Null when [candidate] is a genuine, newer build of the installed app; otherwise what is wrong with it. */
    fun problem(candidate: ApkInfo?, installed: ApkInfo): String? = when {
        candidate == null -> "The download is not a valid Android app."
        candidate.packageName != installed.packageName -> "The download is a different app (${candidate.packageName})."
        candidate.versionCode <= installed.versionCode -> "The download is not newer than the installed app."
        candidate.signers.isEmpty() || candidate.signers != installed.signers ->
            "The download is not signed with the same key as the installed app."
        else -> null
    }
}
