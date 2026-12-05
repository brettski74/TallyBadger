package app.tallybadger.capture.sync

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.core.content.FileProvider
import app.tallybadger.capture.core.Pairing
import app.tallybadger.capture.core.PinnedHttp
import app.tallybadger.capture.logic.AppUpdate
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import javax.net.ssl.SSLException

sealed interface DownloadResult {
    data class Ready(val apk: File) : DownloadResult

    /** [openInBrowser] is set when the phone does not trust the Instance's certificate (it is not the paired one). */
    data class Failed(val message: String, val openInBrowser: Boolean = false) : DownloadResult
}

/** Downloads a newer APK and hands it to Android's package installer. Nothing installs without the owner's tap. */
class AppInstaller(private val context: Context) {
    private val updates = File(context.cacheDir, "updates")

    /** Blocking. The pinned client is used only when [url] is the paired Instance's own address. */
    fun download(url: String, pairing: Pairing?): DownloadResult {
        val client = if (AppUpdate.isPairedInstance(url, pairing)) PinnedHttp.client(pairing!!.sha256) else OkHttpClient()
        return try {
            client.newCall(Request.Builder().url(url).get().build()).execute().use { response ->
                if (!response.isSuccessful) {
                    return DownloadResult.Failed("The Instance has no app to download (HTTP ${response.code}).")
                }
                updates.deleteRecursively()
                updates.mkdirs()
                val target = File(updates, "capture-app.apk")
                response.body!!.byteStream().use { input -> target.outputStream().use { input.copyTo(it) } }
                if (!looksLikeApk(target)) {
                    target.delete()
                    return DownloadResult.Failed("The download was not an Android app.")
                }
                DownloadResult.Ready(target)
            }
        } catch (e: SSLException) {
            DownloadResult.Failed(
                "This phone doesn't trust that server's certificate. Open the link in the browser instead.",
                openInBrowser = true,
            )
        } catch (e: Exception) {
            DownloadResult.Failed("Could not download the app: ${e.message}")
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

    // An APK is a zip file: it starts with "PK".
    private fun looksLikeApk(file: File): Boolean =
        file.inputStream().use { it.read() == 'P'.code && it.read() == 'K'.code }
}
