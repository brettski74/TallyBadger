package app.tallybadger.companion.sync

import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import app.tallybadger.companion.core.ApkDownloader
import app.tallybadger.companion.core.ApkFetch
import app.tallybadger.companion.core.PinnedHttp
import app.tallybadger.companion.logic.ApkCheck
import app.tallybadger.companion.logic.ApkInfo
import app.tallybadger.companion.logic.DownloadPlan
import okhttp3.OkHttpClient
import java.io.File
import java.security.MessageDigest

sealed interface DownloadResult {
    data class Ready(val apk: File) : DownloadResult

    /** Paired, and the server presented another public key: the owner must pair again. Never a browser fallback. */
    data object CertificateChanged : DownloadResult

    /** [openInBrowser] is set only for an unpaired download from a server the phone does not trust. */
    data class Failed(val message: String, val openInBrowser: Boolean = false) : DownloadResult
}

/** Downloads a newer APK, checks it is this app's, and hands it to Android's package installer on the owner's tap. */
class AppInstaller(private val context: Context) {
    private val updates = File(context.cacheDir, "updates")

    /** Blocking. [plan] says whether the pinned client or the phone's normal trust is used. */
    fun download(plan: DownloadPlan, pinnedSha256: String?): DownloadResult {
        val (url, client, paired) = when (plan) {
            is DownloadPlan.Pinned -> Triple(plan.url, PinnedHttp.client(requireNotNull(pinnedSha256)), true)
            is DownloadPlan.Unpinned -> Triple(plan.url, OkHttpClient(), false)
            is DownloadPlan.NeedsConfirmation -> return DownloadResult.Failed("Confirm the download first.")
            is DownloadPlan.Rejected -> return DownloadResult.Failed(plan.message)
        }
        updates.deleteRecursively()
        val target = File(updates, "companion-app.apk")
        return when (val fetched = ApkDownloader.fetch(client, url, target)) {
            is ApkFetch.HttpError -> DownloadResult.Failed("The Instance has no app to download (HTTP ${fetched.code}).")
            ApkFetch.CertificateChanged -> DownloadResult.CertificateChanged
            is ApkFetch.Untrusted ->
                if (paired) DownloadResult.Failed("Could not make a secure connection to the Instance.")
                else DownloadResult.Failed(
                    "This phone doesn't trust that server's certificate. Open the link in the browser instead.",
                    openInBrowser = true,
                )
            is ApkFetch.Failed -> DownloadResult.Failed("Could not download the app: ${fetched.reason}")
            is ApkFetch.Saved -> {
                val problem = ApkCheck.problem(archiveInfo(target), installedInfo())
                if (problem != null) {
                    target.delete()
                    DownloadResult.Failed(problem)
                } else {
                    DownloadResult.Ready(target)
                }
            }
        }
    }

    /** False when Android first needs the owner to allow this app to install packages (settings screen opened). */
    fun install(apk: File): Boolean {
        if (!context.packageManager.canRequestPackageInstalls()) {
            context.startActivity(
                Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
            return false
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", apk)
        context.startActivity(
            Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK),
        )
        return true
    }

    fun openInBrowser(url: String) {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    @Suppress("DEPRECATION")
    private val signingFlags =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) PackageManager.GET_SIGNING_CERTIFICATES
        else PackageManager.GET_SIGNATURES

    private fun archiveInfo(file: File): ApkInfo? =
        context.packageManager.getPackageArchiveInfo(file.path, signingFlags)?.toApkInfo()

    private fun installedInfo(): ApkInfo =
        context.packageManager.getPackageInfo(context.packageName, signingFlags).toApkInfo()

    @Suppress("DEPRECATION")
    private fun PackageInfo.toApkInfo(): ApkInfo {
        val certificates =
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) signingInfo?.apkContentsSigners else signatures
        val code = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) longVersionCode else versionCode.toLong()
        val hashes = certificates.orEmpty().map { sig ->
            MessageDigest.getInstance("SHA-256").digest(sig.toByteArray()).joinToString("") { "%02x".format(it) }
        }.toSet()
        return ApkInfo(packageName, code, hashes)
    }
}
