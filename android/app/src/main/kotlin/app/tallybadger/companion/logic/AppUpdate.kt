package app.tallybadger.companion.logic

import app.tallybadger.companion.core.Pairing
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.net.URI

/** The app version the Instance offers, or the one installed. [code] decides which is newer. */
data class AppVersion(val name: String, val code: Int)

object AppUpdate {
    const val APK_PATH = "/companion-app/apk"
    const val VERSION_PATH = "/companion-app/version"

    fun apkUrl(pairing: Pairing) = pairing.url.trimEnd('/') + APK_PATH

    fun versionUrl(pairing: Pairing) = pairing.url.trimEnd('/') + VERSION_PATH

    /** `{version_name, version_code}` from `GET /companion-app/version`; null for anything else (e.g. a 404 body). */
    fun parseVersion(body: String): AppVersion? = try {
        val o = Json.parseToJsonElement(body).jsonObject
        val name = o["version_name"]?.jsonPrimitive?.contentOrNull
        val code = o["version_code"]?.jsonPrimitive?.intOrNull
        if (name != null && code != null) AppVersion(name, code) else null
    } catch (_: Exception) {
        null
    }

    fun isNewer(offered: AppVersion, installed: AppVersion) = offered.code > installed.code

    /** True when [url] has the paired Instance's scheme, host and port, so the pinned client may fetch it. */
    fun isPairedInstance(url: String, pairing: Pairing?): Boolean {
        if (pairing == null) return false
        return try {
            val a = URI(url)
            val b = URI(pairing.url)
            a.scheme.equals(b.scheme, ignoreCase = true) && a.host.equals(b.host, ignoreCase = true) &&
                portOf(a) == portOf(b)
        } catch (_: Exception) {
            false
        }
    }

    private fun portOf(uri: URI) = if (uri.port != -1) uri.port else if (uri.scheme.equals("https", true)) 443 else 80
}
